// SPDX-License-Identifier: EPL-2.0
package org.eclipse.kura.asset.provider;

import static org.junit.jupiter.api.Assertions.*;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.stream.IntStream;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

@Timeout(15)
class AssetExecutionTest {

    @Test
    void blockedIoDoesNotBlockConfigurationOrOtherAssetsAndIoIsFifo() throws Exception {
        var first = new BaseAsset().initBaseAssetExecutor();
        var second = new BaseAsset().initBaseAssetExecutor();
        var entered = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        var order = new ArrayList<Integer>();
        try {
            var blocked = first.runIO(() -> {
                entered.countDown();
                release.await();
                order.add(1);
                return Thread.currentThread();
            });
            assertTrue(entered.await(5, TimeUnit.SECONDS));
            var queued = first.runIO(() -> order.add(2));
            var config = new AtomicReference<Thread>();
            first.runConfig(() -> config.set(Thread.currentThread())).get(5, TimeUnit.SECONDS);
            assertTrue(config.get().isVirtual());
            assertTrue(second.runIO(() -> Thread.currentThread().isVirtual()).get(5, TimeUnit.SECONDS));
            assertFalse(queued.isDone());
            release.countDown();
            var worker = blocked.get();
            assertTrue(worker.isVirtual());
            assertTrue(queued.get());
            assertEquals(List.of(1, 2), order);
            // Empty queues do not keep workers around after the burst.
            worker.join(2000);
            assertFalse(worker.isAlive());
            assertEquals(3, first.runIO(() -> 3).get());
        } finally {
            release.countDown();
            first.shutdown();
            second.shutdown();
        }
    }

    @Test
    void shutdownDrainsAcceptedConfigurationWorkEvenAfterFailure() throws Exception {
        var executor = new BaseAsset().initBaseAssetExecutor();
        var entered = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        try {
            var first = executor.runConfig(() -> {
                entered.countDown();
                try {
                    release.await();
                } catch (InterruptedException e) {
                    throw new IllegalStateException(e);
                }
                throw new IllegalStateException("expected failure");
            });
            assertTrue(entered.await(5, TimeUnit.SECONDS));
            var order = new ArrayList<Integer>();
            var results = IntStream.range(0, 100).mapToObj(n -> executor.runConfig(() -> order.add(n))).toList();
            executor.shutdown();
            assertTrue(executor.runConfig(() -> fail("already closed")).isCompletedExceptionally());
            release.countDown();
            assertThrows(ExecutionException.class, first::get);
            CompletableFuture.allOf(results.toArray(CompletableFuture[]::new)).get(5, TimeUnit.SECONDS);
            assertEquals(IntStream.range(0, 100).boxed().toList(), order);
            assertThrows(RejectedExecutionException.class, () -> executor.runIO(() -> 1));
        } finally {
            release.countDown();
            executor.shutdown();
        }
    }

    @Test
    void sharedExecutorIsNotClosedAndRejectionDoesNotHangTheCaller() throws Exception {
        try (var shared = Executors.newSingleThreadExecutor()) {
            var owner = new BaseAssetExecutor(shared, true, shared, true);
            owner.shutdown();
            assertTrue(shared.submit(() -> true).get());
            shared.shutdown();
            assertTrue(owner.runConfig(() -> fail("rejected")).isCompletedExceptionally());
        }
    }
}
