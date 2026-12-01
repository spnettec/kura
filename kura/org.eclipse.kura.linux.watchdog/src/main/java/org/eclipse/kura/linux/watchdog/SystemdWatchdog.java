/*******************************************************************************
 * Copyright (c) 2026 Eurotech and/or its affiliates and others
 *
 * This program and the accompanying materials are made
 * available under the terms of the Eclipse Public License 2.0
 * which is available at https://www.eclipse.org/legal/epl-2.0/
 *
 * SPDX-License-Identifier: EPL-2.0
 *******************************************************************************/
package org.eclipse.kura.linux.watchdog;

import java.util.concurrent.TimeUnit;

import com.sun.jna.Library;
import com.sun.jna.Native;
import com.sun.jna.ptr.LongByReference;

final class SystemdWatchdog {

    interface Daemon extends Library {

        int sd_notify(int unsetEnvironment, String message);

        int sd_watchdog_enabled(int unsetEnvironment, LongByReference timeoutUsec);
    }

    private final Daemon daemon;
    private long timeoutUsec;
    private boolean dynamic;

    SystemdWatchdog() {
        this(Native.load("libsystemd.so.0", Daemon.class));
    }

    SystemdWatchdog(Daemon daemon) {
        this.daemon = daemon;
    }

    boolean arm(int intervalMillis) {
        var inherited = new LongByReference();
        int configured = this.daemon.sd_watchdog_enabled(0, inherited);
        if (configured < 0 || (configured > 0 && inherited.getValue() <= 0)) {
            return false;
        }

        boolean configureDynamically = configured == 0;
        long timeout = configureDynamically ? TimeUnit.MILLISECONDS.toMicros(3L * intervalMillis)
                : inherited.getValue();
        String message = configureDynamically ? "WATCHDOG_USEC=" + timeout + "\nWATCHDOG=1" : "WATCHDOG=1";
        if (this.daemon.sd_notify(0, message) <= 0) {
            return false;
        }
        this.timeoutUsec = timeout;
        this.dynamic = configureDynamically;
        return true;
    }

    long refreshIntervalMillis(int intervalMillis) {
        return Math.min(intervalMillis, Math.max(1L, TimeUnit.MICROSECONDS.toMillis(this.timeoutUsec / 2)));
    }

    boolean keepAlive() {
        return this.daemon.sd_notify(0, "WATCHDOG=1") > 0;
    }

    boolean disarm() {
        // The unit owns a fixed WatchdogSec setting. Keep serving it until the
        // operator removes that setting and restarts with the new configuration.
        return this.dynamic && this.daemon.sd_notify(0, "WATCHDOG_USEC=0") > 0;
    }

    boolean allowShutdown(long gracePeriodMillis) {
        if (!this.dynamic) {
            return true;
        }
        long gracePeriodUsec = Math.max(this.timeoutUsec, TimeUnit.MILLISECONDS.toMicros(gracePeriodMillis));
        return this.daemon.sd_notify(0, "WATCHDOG_USEC=" + gracePeriodUsec + "\nWATCHDOG=1") > 0;
    }
}
