/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.testing.configuration.fixture;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Hashtable;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

import org.eclipse.kura.KuraException;
import org.eclipse.kura.audit.AuditContext;
import org.eclipse.kura.configuration.ConfigurationOperationReceiptService;
import org.eclipse.kura.configuration.ConfigurationRevisionService;
import org.eclipse.kura.configuration.ConfigurationRevisionService.Creation;
import org.eclipse.kura.configuration.ConfigurationRevisionService.Rejected;
import org.eclipse.kura.core.configuration.ComponentConfigurationImpl;
import org.eclipse.kura.core.configuration.ConfigurationChangeEvent;
import org.osgi.framework.FrameworkUtil;
import org.osgi.service.cm.ConfigurationAdmin;
import org.osgi.service.event.Event;
import org.osgi.service.event.EventAdmin;
import org.osgi.service.event.EventConstants;
import org.osgi.service.event.EventHandler;

final class RecordedPlanEvents {
    private static final String CHANGE = ConfigurationChangeEvent.CONF_CHANGE_EVENT_TOPIC;
    private static final String END = "test/kura/plan/END";

    static void check(ConfigurationServiceScenarios scenarios, ConfigurationRevisionService revisions,
            Path snapshots) throws Exception {
        var ctx = FrameworkUtil.getBundle(RecordedPlanEvents.class).getBundleContext();
        var eventRef = ctx.getServiceReference(EventAdmin.class);
        var receiptRef = ctx.getServiceReference(ConfigurationOperationReceiptService.class);
        var cmRef = ctx.getServiceReference(ConfigurationAdmin.class);
        var cm = ctx.getService(cmRef);
        var events = ctx.getService(eventRef);
        var receipts = ctx.getService(receiptRef);
        var session = UUID.randomUUID().toString();
        var topics = new Hashtable<String, Object>();
        topics.put(EventConstants.EVENT_TOPIC, new String[] { CHANGE, END });
        var received = new LinkedBlockingQueue<String>();
        var handler = ctx.registerService(EventHandler.class, event -> {
            if (session.equals(event.getProperty("session"))) received.add(event.getTopic());
        }, topics);
        try (var scope = AuditContext.openScope(new AuditContext(Map.of("session.id", session)))) {
            var committed = scenarios.submitIdentifiedPlan();
            assertEquals(ConfigurationOperationReceiptService.State.CORE_COMMITTED, receipts.getOperationReceipt(committed).state());
            expect(events, received, session, committed, "committed", 1);

            String conflicting = "op-" + UUID.randomUUID();
            String pid = "org.eclipse.kura.core.configuration.CfgSvcTestComponent";
            String unchanged = "op-" + UUID.randomUUID();
            var revision = revisions.readRevision(pid);
            revisions.applyConfigurationPlanIfUnchanged(unchanged,
                    List.of(new ComponentConfigurationImpl(pid, null, Map.of("field.test", 7))),
                    List.of(), Set.of(), Map.of(pid, revision.revision()));
            assertEquals(ConfigurationOperationReceiptService.State.CORE_COMMITTED, receipts.getOperationReceipt(unchanged).state());
            expect(events, received, session, unchanged, "same-value-commit", 1);

            String empty = "op-" + UUID.randomUUID();
            assertThrows(Rejected.class, () -> revisions.applyConfigurationPlanIfUnchanged(empty,
                    List.of(), List.of(), Set.of(), Map.of()));
            assertEquals(ConfigurationOperationReceiptService.State.NOT_FOUND, receipts.getOperationReceipt(empty).state());
            expect(events, received, session, empty, "empty", 0);

            assertThrows(Rejected.class, () -> revisions.applyConfigurationPlanIfUnchanged(conflicting,
                    List.of(), List.of(), Set.of(pid), Map.of(pid, "0".repeat(64)),
                    new ConfigurationRevisionService.DeletionGuard(Map.of(), Set.of())));
            assertEquals(ConfigurationOperationReceiptService.State.REJECTED, receipts.getOperationReceipt(conflicting).state());
            expect(events, received, session, conflicting, "rejected", 0);

            assertThrows(Rejected.class, () -> revisions.applyConfigurationPlanIfUnchanged(committed,
                    List.of(), List.of(new Creation("other.factory", "other.instance", Map.of())), Set.of(), Map.of()));
            assertEquals(ConfigurationOperationReceiptService.State.CORE_COMMITTED, receipts.getOperationReceipt(committed).state());
            expect(events, received, session, committed, "duplicate", 0);

            String partial = "op-" + UUID.randomUUID();
            var backup = snapshots.resolveSibling("saved-snapshots");
            Files.move(snapshots, backup);
            try {
                Files.createFile(snapshots);
                assertThrows(KuraException.class, () -> revisions.applyConfigurationPlanIfUnchanged(partial, List.of(),
                        List.of(new Creation("org.eclipse.kura.core.configuration.TestFactoryComponent", "partial_plan_fixture", Map.of())),
                        Set.of(), Map.of()));
                assertEquals(ConfigurationOperationReceiptService.State.UNKNOWN, receipts.getOperationReceipt(partial).state());
                var changed = cm.listConfigurations("(kura.service.pid=partial_plan_fixture)");
                assertNotNull(changed);
                assertEquals(1, changed.length);
                assertEquals("org.eclipse.kura.core.configuration.TestFactoryComponent", changed[0].getFactoryPid());
                System.out.println("partial CM instance exists; receipt UNKNOWN; snapshot path " + snapshots);
                expect(events, received, session, partial, "partial", 0);
            } finally {
                Files.deleteIfExists(snapshots);
                Files.move(backup, snapshots);
            }
        } finally {
            handler.unregister();
            ctx.ungetService(cmRef);
            ctx.ungetService(receiptRef);
            ctx.ungetService(eventRef);
        }
    }

    private static void expect(EventAdmin events, LinkedBlockingQueue<String> received, String session,
            String id, String outcome, int expected) throws InterruptedException {
        events.postEvent(new Event(END, Map.of("session", session)));
        int count = 0;
        for (String topic; !END.equals(topic = received.poll(5, TimeUnit.SECONDS)); count++) {
            assertEquals(CHANGE, topic, "event delivery barrier");
        }
        System.out.println("plan " + outcome + " session events=" + count + " id=" + id);
        assertEquals(expected, count, outcome);
    }
}
