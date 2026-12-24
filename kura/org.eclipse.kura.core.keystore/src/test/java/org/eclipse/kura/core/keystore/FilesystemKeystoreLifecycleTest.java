/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.core.keystore;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.nio.channels.FileChannel;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

import org.eclipse.kura.KuraErrorCode;
import org.eclipse.kura.KuraException;
import org.eclipse.kura.KuraRuntimeException;
import org.eclipse.kura.configuration.ConfigurationService;
import org.eclipse.kura.core.testutil.TestUtil;
import org.eclipse.kura.crypto.CryptoService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.osgi.service.component.ComponentContext;

@Timeout(10)
class FilesystemKeystoreLifecycleTest {
    @TempDir
    Path directory;

    private static FilesystemKeystoreServiceImpl createService() throws KuraException {
        FilesystemKeystoreServiceImpl service = new FilesystemKeystoreServiceImpl();
        CryptoService crypto = mock(CryptoService.class);
        when(crypto.encryptAes(any(char[].class))).thenAnswer(call -> call.getArgument(0));
        when(crypto.decryptAes(any(char[].class))).thenAnswer(call -> call.getArgument(0));
        service.setCryptoService(crypto);
        return service;
    }

    @Test
    void shouldKeepRecordsUntilAcknowledgedAndRetireThemAfterAnOverlappingWrite() throws Exception {
        FilesystemKeystoreServiceImpl service = createService();
        ConfigurationService configuration = mock(ConfigurationService.class, RETURNS_DEEP_STUBS);
        service.setConfigurationService(configuration);
        CompletableFuture<Thread> updater = new CompletableFuture<>();
        CountDownLatch acknowledge = new CountDownLatch(1);
        // A failed snapshot must keep both recovery names until the next configuration attempt.
        doThrow(new KuraException(KuraErrorCode.CONFIGURATION_SNAPSHOT_TAKING)).doAnswer(call -> {
            assertFalse(Thread.holdsLock(service.keystoreLock), "Configuration callbacks must be free to update");
            updater.complete(Thread.currentThread());
            assertTrue(acknowledge.await(3, TimeUnit.SECONDS));
            return null;
        }).when(configuration).updateConfiguration(eq("lifecycle.test"), anyMap());

        service.activate(mock(ComponentContext.class, RETURNS_DEEP_STUBS), Map.of("kura.service.pid", "lifecycle.test",
                "keystore.path", this.directory.resolve("store.p12").toString(), "keystore.password", "changeit",
                "randomize.password", true, "crl.management.enabled", false));
        try {
            ScheduledFuture<?> task = (ScheduledFuture<?>) TestUtil.getFieldValue(service, "selfUpdaterFuture");
            Thread worker = updater.get(5, TimeUnit.SECONDS);
            Path workspace;
            try (var entries = Files.list(this.directory)) {
                workspace = entries.filter(Files::isDirectory).findFirst().orElseThrow();
            }
            // Model a concurrent configuration callback holding the service monitor and the store file lock.
            synchronized (service.keystoreLock) {
                try (var channel = FileChannel.open(workspace.resolve("lock"), StandardOpenOption.WRITE);
                        var lock = channel.lock()) {
                    assertEquals(2, countPasswordRecords(workspace));
                    acknowledge.countDown();
                    awaitBlockedWriter(worker, task);
                }
            }
            // The periodic updater stops itself with a KuraRuntimeException after acknowledgement.
            assertInstanceOf(KuraRuntimeException.class,
                    assertThrows(ExecutionException.class, () -> task.get(2, TimeUnit.SECONDS)).getCause());
            assertEquals(0, countPasswordRecords(workspace));
            verify(configuration, times(2)).updateConfiguration(eq("lifecycle.test"), anyMap());
        } finally {
            acknowledge.countDown();
            service.deactivate();
        }
    }

    private static void awaitBlockedWriter(Thread worker, ScheduledFuture<?> task) throws InterruptedException {
        var threads = ManagementFactory.getThreadMXBean();
        // @Timeout bounds this handshake even if the updater stops making progress.
        while (!task.isDone()) {
            var info = threads.getThreadInfo(worker.threadId());
            if (info != null && info.getThreadState() == Thread.State.BLOCKED
                    && info.getLockOwnerId() == Thread.currentThread().threadId()) {
                return;
            }
            Thread.sleep(5);
        }
        fail("Cleanup must wait for the in-process writer");
    }

    private static long countPasswordRecords(Path workspace) throws IOException {
        try (var files = Files.list(workspace)) {
            return files.filter(p -> p.getFileName().toString().startsWith("password-change-")).count();
        }
    }

    @ParameterizedTest
    @ValueSource(booleans = { false, true })
    void shouldStopPasswordUpdaterOnDeactivation(boolean randomizePassword) throws Exception {
        FilesystemKeystoreServiceImpl service = createService();
        ScheduledExecutorService executor = null;
        try {
            service.activate(mock(ComponentContext.class), Map.of("kura.service.pid", "lifecycle.test",
                    "keystore.path", this.directory.resolve("store.p12").toString(), "keystore.password", "changeit",
                    "randomize.password", randomizePassword, "crl.management.enabled", false));
            executor = (ScheduledExecutorService) TestUtil.getFieldValue(service, "selfUpdaterExecutor");
            ScheduledFuture<?> task = (ScheduledFuture<?>) TestUtil.getFieldValue(service, "selfUpdaterFuture");
            if (randomizePassword) {
                assertNotNull(task, "Activation must schedule the pending password configuration update");
                assertFalse(task.isDone());
            }
            service.deactivate();
            if (task != null) {
                assertTrue(task.isCancelled());
            }
            assertTrue(executor.isShutdown(), "Deactivation must release its owned password updater");
            assertTrue(executor.awaitTermination(2, TimeUnit.SECONDS));
        } finally {
            // Preserve bounded cleanup even when demonstrating the pre-fix leak.
            if (executor != null) {
                executor.shutdownNow();
                assertTrue(executor.awaitTermination(2, TimeUnit.SECONDS));
            }
        }
    }
}
