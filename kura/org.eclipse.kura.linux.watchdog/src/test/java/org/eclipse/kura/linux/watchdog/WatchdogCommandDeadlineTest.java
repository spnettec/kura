/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.linux.watchdog;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import java.util.concurrent.TimeUnit;
import org.eclipse.kura.KuraException;
import org.junit.jupiter.api.Test;

class WatchdogCommandDeadlineTest {
    @Test void boundSyncAndServiceWaitsWithoutUsingAnOperatingSystemCommand() throws Exception {
        for (String command : new String[] { "sync", "stop-service" }) {
            Process process = mock(Process.class);
            var service = new WatchdogServiceImpl() {
                @Override protected Process startCommand(String value) {
                    assertEquals(command, value);
                    return process;
                }
            };
            assertThrows(KuraException.class, () -> service.runCommand(command));
            verify(process).waitFor(command.equals("sync") ? 5 : 30, TimeUnit.SECONDS);
            verify(process).destroyForcibly();
            verify(process, never()).waitFor();
        }
    }
}
