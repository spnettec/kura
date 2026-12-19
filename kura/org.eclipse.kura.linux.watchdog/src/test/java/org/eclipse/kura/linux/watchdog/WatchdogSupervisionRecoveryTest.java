/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.linux.watchdog;

import static org.junit.jupiter.api.Assertions.*;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.eclipse.kura.core.testutil.TestUtil;
import org.eclipse.kura.watchdog.WatchdogState;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

class WatchdogSupervisionRecoveryTest {
    @TempDir Path directory;
    private final Probe service = new Probe();

    @AfterEach void close() {
        service.deactivate();
    }

    @ParameterizedTest
    @ValueSource(ints = { Integer.MIN_VALUE, -1, 0, 999, 60001, Integer.MAX_VALUE })
    void invalidIntervalDefaultsOnlyOnFirstActivation(int invalid) throws Exception {
        service.activate(settings("first", invalid));
        awaitUpdate();
        assertEquals(10000, service.getWatchdogStatus().getRefreshIntervalMs());
        service.updated(settings("first", 1000));
        service.updated(settings("next", invalid));
        awaitUpdate();
        assertEquals(1000, service.getWatchdogStatus().getRefreshIntervalMs());
        assertEquals("first", service.getWatchdogStatus().getDevicePath().orElseThrow());
        service.updated(settings("first", 60000));
        awaitUpdate();
        assertEquals(60000, service.getWatchdogStatus().getRefreshIntervalMs());
        assertEquals(1, service.opens.get());
    }

    @ParameterizedTest
    @ValueSource(booleans = { false, true })
    void failedSwitchRestoresPriorSupervisionAndAllowsRetry(boolean error) throws Exception {
        service.activate(settings("first", 1000));
        awaitUpdate();
        service.failSwitch = true;
        service.throwError = error;
        service.updated(settings("next", 2000));
        awaitUpdate();
        assertEquals(WatchdogState.SUPERVISING, service.getWatchdogStatus().getState());
        assertEquals("first", service.getWatchdogStatus().getDevicePath().orElseThrow());
        assertEquals(1000, service.getWatchdogStatus().getRefreshIntervalMs());
        assertTrue(service.refreshes.await(3, TimeUnit.SECONDS));
        service.failSwitch = false;
        service.updated(settings("next", 2000));
        awaitUpdate();
        assertEquals("next", service.getWatchdogStatus().getDevicePath().orElseThrow());
        assertEquals(2000, service.getWatchdogStatus().getRefreshIntervalMs());
        assertEquals(0, service.reboots.get());
    }

    @ParameterizedTest
    @ValueSource(ints = { -1, 300001, Integer.MAX_VALUE })
    void rebootGraceDefaultsAtStartupAndRejectsAnInvalidUpdate(int invalid) throws Exception {
        service.activate(Map.of("rebootGracePeriod", invalid));
        awaitUpdate();
        assertEquals(300000, options().getRebootGracePeriod());
        service.updated(Map.of("rebootGracePeriod", 0));
        service.updated(Map.of("rebootGracePeriod", invalid, "enabled", true));
        awaitUpdate();
        assertEquals(0, options().getRebootGracePeriod());
        assertFalse(options().isEnabled());
        service.updated(Map.of("rebootGracePeriod", 300000));
        awaitUpdate();
        assertEquals(300000, options().getRebootGracePeriod());
    }

    private WatchdogServiceOptions options() throws Exception {
        return (WatchdogServiceOptions) TestUtil.getFieldValue(service, "options");
    }

    @Test void failedActivationIsVisibleAndCanRecover() throws Exception {
        service.failSwitch = true;
        service.activate(settings("next", 1000));
        awaitUpdate();
        assertEquals(WatchdogState.DEVICE_UNAVAILABLE, service.getWatchdogStatus().getState());
        assertFalse(service.getWatchdogStatus().isDeviceOpen());
        service.failSwitch = false;
        service.updated(settings("next", 1000));
        awaitUpdate();
        assertEquals(WatchdogState.SUPERVISING, service.getWatchdogStatus().getState());
    }

    @Test void unexpectedRefreshErrorDoesNotCancelLaterTicks() throws Exception {
        service.failFirstRefresh = true;
        service.activate(settings("first", 1000));
        assertTrue(service.refreshes.await(5, TimeUnit.SECONDS));
        assertFalse(service.failFirstRefresh);
        assertEquals(0, service.reboots.get());
    }

    @Test void criticalSupervisionFailureRequestsExactlyOneReboot() throws Exception {
        service.failSupervision = true;
        service.activate(settings("first", 1000));
        assertTrue(service.checked.await(5, TimeUnit.SECONDS));
        awaitUpdate();
        assertEquals(1, service.reboots.get());
        assertTrue(Files.readString(directory.resolve("cause")).contains("watchdog-poll-failure: java.lang.AssertionError"));
        assertEquals(WatchdogState.REBOOT_REQUESTED, service.getWatchdogStatus().getState());
    }

    private Map<String, Object> settings(String device, int period) {
        return Map.of("enabled", true, "watchdogDevice", device, "pingInterval", period,
                "rebootCauseFilePath", directory.resolve("cause").toString());
    }

    private void awaitUpdate() throws Exception {
        var executor = (ScheduledExecutorService) TestUtil.getFieldValue(service, "pollExecutor");
        executor.submit(() -> {}).get(5, TimeUnit.SECONDS);
    }

    private static class Probe extends SafeWatchdogService {
        private final CountDownLatch refreshes = new CountDownLatch(2);
        private final CountDownLatch checked = new CountDownLatch(2);
        private final AtomicInteger reboots = new AtomicInteger();
        private final AtomicInteger opens = new AtomicInteger();
        private volatile boolean failSwitch;
        private volatile boolean throwError;
        private volatile boolean failSupervision;
        private volatile boolean failFirstRefresh;

        @Override protected int getMinPingInterval() { return WatchdogServiceOptions.MIN_PING_INTERVAL_MS; }
        @Override protected boolean isWatchdogDeviceAvailable(String path) { return true; }
        @Override protected void rebootSystem() { reboots.incrementAndGet(); }

        @Override protected void checkCriticalComponents() {
            checked.countDown();
            if (failSupervision) {
                throw new AssertionError("component check");
            }
            super.checkCriticalComponents();
        }

        @Override protected WatchdogDevice createWatchdogDevice(String path) {
            if (failSwitch && "next".equals(path)) {
                if (throwError) {
                    throw new AssertionError("open");
                }
                throw new IllegalStateException("open");
            }
            opens.incrementAndGet();
            return new WatchdogDevice() {
                @Override public void keepAlive() {
                    if (failFirstRefresh) {
                        failFirstRefresh = false;
                        throw new AssertionError("test tick");
                    }
                    refreshes.countDown();
                }
                @Override public int getTimeout() { return 120; }
                @Override public void disarm() {}
                @Override public void close() {}
            };
        }
    }
}
