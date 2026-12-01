/*******************************************************************************
 * Copyright (c) 2026 Contributors to the Eclipse Foundation
 * SPDX-License-Identifier: EPL-2.0
 *******************************************************************************/
package org.eclipse.kura.linux.watchdog;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.time.Duration;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.TimeUnit;

import org.eclipse.kura.linux.watchdog.SystemdWatchdog.Daemon;
import org.eclipse.kura.linux.watchdog.WatchdogServiceOptions.WatchdogMode;
import org.eclipse.kura.watchdog.WatchdogState;
import org.junit.jupiter.api.Test;

import com.sun.jna.ptr.LongByReference;

class SystemdWatchdogTest {

    @Test
    void startsAndStopsDynamicWatchdogFromTheSameMain() {
        Daemon daemon = reachableDaemon();
        var watchdog = new SystemdWatchdog(daemon);

        assertTrue(watchdog.arm(10_000));
        assertEquals(10_000, watchdog.refreshIntervalMillis(10_000));
        assertTrue(watchdog.keepAlive());
        assertTrue(watchdog.allowShutdown(300_000));
        assertTrue(watchdog.disarm());

        var messages = org.mockito.Mockito.inOrder(daemon);
        messages.verify(daemon).sd_watchdog_enabled(eq(0), any());
        messages.verify(daemon).sd_notify(0, "WATCHDOG_USEC=30000000\nWATCHDOG=1");
        messages.verify(daemon).sd_notify(0, "WATCHDOG=1");
        messages.verify(daemon).sd_notify(0, "WATCHDOG_USEC=300000000\nWATCHDOG=1");
        messages.verify(daemon).sd_notify(0, "WATCHDOG_USEC=0");
        messages.verifyNoMoreInteractions();
    }

    @Test
    void respectsAnInheritedManagerTimeout() {
        Daemon daemon = reachableDaemon();
        when(daemon.sd_watchdog_enabled(eq(0), any())).thenAnswer(call -> {
            call.<LongByReference>getArgument(1).setValue(5_001_000);
            return 1;
        });
        var watchdog = new SystemdWatchdog(daemon);

        assertTrue(watchdog.arm(10_000));
        assertEquals(2_500, watchdog.refreshIntervalMillis(10_000));
        assertTrue(watchdog.allowShutdown(300_000));
        assertFalse(watchdog.disarm());
        verify(daemon).sd_notify(0, "WATCHDOG=1");
        verify(daemon, never()).sd_notify(eq(0), org.mockito.ArgumentMatchers.startsWith("WATCHDOG_USEC="));
    }

    @Test
    void missingSocketAndInvalidManagerEnvironmentCannotArm() {
        Daemon missingSocket = mock(Daemon.class);
        assertFalse(new SystemdWatchdog(missingSocket).arm(10_000));

        Daemon invalidEnvironment = mock(Daemon.class);
        when(invalidEnvironment.sd_watchdog_enabled(eq(0), any())).thenReturn(-22);
        assertFalse(new SystemdWatchdog(invalidEnvironment).arm(10_000));
        verify(invalidEnvironment, never()).sd_notify(anyInt(), anyString());
    }

    @Test
    void enabledServiceReportsARefreshWithoutADeviceAndCanBeDisabled() throws Exception {
        Daemon daemon = reachableDaemon();
        var service = new Service(daemon);
        try {
            service.activate(Map.of("enabled", true, "watchdogMode", "systemd", "pingInterval", 100));
            await(() -> service.getWatchdogStatus().getState() == WatchdogState.SUPERVISING);
            var status = service.getWatchdogStatus();
            assertFalse(status.isDeviceOpen());
            assertTrue(status.getDevicePath().isEmpty());
            assertTrue(status.getLastRefreshTime().isPresent());
            assertEquals(0, service.getHardwareTimeout());

            service.updated(Map.of("enabled", false, "watchdogMode", "systemd"));
            await(() -> service.getWatchdogStatus().getState() == WatchdogState.DISABLED);
            verify(daemon).sd_notify(0, "WATCHDOG_USEC=0");
        } finally {
            service.deactivate();
        }
    }

    @Test
    void disconnectedManagerIsReportedAsDegraded() throws Exception {
        var service = new Service(mock(Daemon.class));
        try {
            service.activate(Map.of("enabled", true, "watchdogMode", "systemd"));
            await(() -> service.getWatchdogStatus().getState() == WatchdogState.DEVICE_UNAVAILABLE);
            assertTrue(service.getWatchdogStatus().getLastRefreshTime().isEmpty());
            assertFalse(service.getWatchdogStatus().isDeviceOpen());
        } finally {
            service.deactivate();
        }
    }

    @Test
    void originalConfigurationUsesDirectMode() {
        assertEquals(WatchdogMode.DIRECT, new WatchdogServiceOptions(Map.of("enabled", true)).getWatchdogMode());
        assertThrows(IllegalArgumentException.class,
                () -> new WatchdogServiceOptions(Map.of("watchdogMode", "unknown")));
    }

    private static Daemon reachableDaemon() {
        Daemon daemon = mock(Daemon.class);
        when(daemon.sd_notify(eq(0), anyString())).thenReturn(1);
        return daemon;
    }

    private static void await(Callable<Boolean> condition) throws Exception {
        long start = System.nanoTime();
        while (!condition.call()) {
            assertTrue(System.nanoTime() - start < Duration.ofSeconds(3).toNanos(), "Watchdog status did not change");
            TimeUnit.MILLISECONDS.sleep(10);
        }
    }

    private static final class Service extends SafeWatchdogService {
        private final Daemon daemon;

        Service(Daemon daemon) {
            this.daemon = daemon;
        }

        @Override
        SystemdWatchdog createSystemdWatchdog() {
            return new SystemdWatchdog(this.daemon);
        }
    }
}
