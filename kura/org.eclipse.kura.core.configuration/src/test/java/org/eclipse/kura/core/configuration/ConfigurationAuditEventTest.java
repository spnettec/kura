/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.core.configuration;

import java.util.Map;

import org.eclipse.kura.KuraException;
import org.eclipse.kura.audit.AuditContext;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.junit.jupiter.api.parallel.Resources;
import org.osgi.service.event.EventAdmin;

import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;

@ResourceLock(Resources.SYSTEM_PROPERTIES)
class ConfigurationAuditEventTest {

    @Test
    void rejectedSnapshotDoesNotNotifyOtherSessions() {
        checkRejectedOperation(ConfigurationServiceAuditFacade::snapshot);
    }

    @Test
    void rejectedRollbackDoesNotNotifyOtherSessions() {
        checkRejectedOperation(ConfigurationServiceAuditFacade::rollback);
    }

    private void checkRejectedOperation(Operation operation) {
        var facade = new ConfigurationServiceAuditFacade();
        var events = mock(EventAdmin.class);
        facade.setEventAdmin(events);
        String previous = System.setProperty(ControlledRecovery.REQUEST_PROPERTY, "audit-event-test");
        try (var scope = AuditContext.openScope(new AuditContext(Map.of("session.id", "test-session")))) {
            assertThrows(KuraException.class, () -> operation.run(facade));
            verifyNoInteractions(events);
        } finally {
            if (previous == null) {
                System.clearProperty(ControlledRecovery.REQUEST_PROPERTY);
            } else {
                System.setProperty(ControlledRecovery.REQUEST_PROPERTY, previous);
            }
        }
    }

    private interface Operation {
        long run(ConfigurationServiceAuditFacade facade) throws KuraException;
    }
}
