/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.core.configuration;

import static org.eclipse.kura.core.configuration.ConfigurationPlanAdmissionTest.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import java.nio.file.Path;
import java.util.*;
import org.eclipse.kura.configuration.ComponentConfiguration;
import org.eclipse.kura.configuration.ConfigurationOperationReceiptService.State;
import org.eclipse.kura.configuration.ConfigurationRevisionService.Rejected;
import org.eclipse.kura.system.SystemService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class SnapshotImportAdmissionTest {
    @TempDir Path data;

    private static class ImportFixture extends Fixture {
        ImportFixture() throws Exception {}
        @Override public Set<Long> getSnapshots() { return Set.of(3L, 7L); }
    }
    private static String id() { return "op-" + UUID.randomUUID(); }

    @Test
    void thousandUpdatesShareOneIntentOneSnapshotAndOneNonReplayableReceipt() throws Exception {
        var system = mock(SystemService.class);
        when(system.getKuraDataDirectory()).thenReturn(data.toString());
        var reader = new ConfigurationOperationReceiptServiceImpl();
        reader.setSystemService(system);
        var service = new ImportFixture();
        service.initializeIntentJournal(data);
        var revisions = new HashMap<String,String>();
        var updates = new ArrayList<ComponentConfiguration>();
        for (int i = 0; i < 1000; i++) {
            String pid = "sensor." + i;
            service.values.put(pid, new HashMap<>(Map.of("name", "old")));
            revisions.put(pid, service.readRevision(pid).revision());
            updates.add(update(pid, "new"));
        }
        assertThrows(Rejected.class, () -> service.applyConfigurationPlanIfUnchanged(
                id(), updates, List.of(), Set.of(), revisions));
        var stale = id();
        assertThrows(Rejected.class, () -> service.applySnapshotImportIfUnchanged(
                stale, 3, updates, List.of(), revisions, Map.of()));
        assertEquals(State.REJECTED, reader.getOperationReceipt(stale).state());
        assertEquals(0, service.dispatched.size());
        String request = id();
        service.applySnapshotImportIfUnchanged(request, 7, updates, List.of(), revisions, Map.of());
        assertEquals(1, service.snapshots);
        assertEquals(1000, service.dispatched.size());
        var receipt = reader.getOperationReceipt(request);
        assertEquals(State.CORE_COMMITTED, receipt.state());
        assertEquals(revisions.keySet(), receipt.updatedPids());
        assertThrows(Rejected.class, () -> service.applySnapshotImportIfUnchanged(
                request, 7, updates, List.of(), revisions, Map.of()));
        assertEquals(1, service.snapshots);
    }

    @Test
    void removalOnlyFromReviewedSelfFieldsAndOnlyWhenExplicit() throws Exception {
        var service = new ImportFixture();
        service.initializeIntentJournal(data);
        service.values.get(FIRST).put("old#name","old");
        var guards = service.baseline();
        var drop = Map.of(FIRST, Set.of("old#name"));
        List<ComponentConfiguration> updates = List.of(update(FIRST,"changed"));
        assertThrows(Rejected.class, () -> service.applySnapshotImportIfUnchanged(
                id(), 7, updates, List.of(), guards, drop));
        var field = ConfigurationServiceImpl.class.getDeclaredField("activatedSelfConfigComponents");
        field.setAccessible(true);
        @SuppressWarnings("unchecked") var self = (Set<String>) field.get(service);
        self.add(FIRST);
        for (String invalid : List.of("service.factoryPid", "name", "missing")) {
            assertThrows(Rejected.class, () -> service.applySnapshotImportIfUnchanged(
                    id(), 7, updates, List.of(), guards, Map.of(FIRST, Set.of(invalid))));
        }
        assertTrue(service.dispatched.isEmpty());
        service.delayed = true;
        service.applySnapshotImportIfUnchanged(id(), 7, updates, List.of(), guards, drop);
        assertEquals(Map.of("name","changed", "service.factoryPid",FACTORY), service.callbacks.get(FIRST));
        service.values.get(FIRST).put("name", "changed");
        assertThrows(Rejected.class, () -> service.readRevision(FIRST));
        service.values.get(FIRST).remove("old#name");
        assertNotEquals(guards.get(FIRST), service.readRevision(FIRST).revision());
    }

    @Test
    void rejectUnrepresentableUpdatesAndCreationsBeforeDispatch() throws Exception {
        var service = new ImportFixture();
        service.initializeIntentJournal(data);
        var guards = service.baseline();
        var tooLong = "大".repeat(5500);
        var oversized = new HashMap<String, Object>();
        for (int i=0; i<22; i++) oversized.put("field" + i, "a".repeat(13000));
        var candidates = List.<Map<String,Object>>of(Map.of("name", tooLong), oversized,
                Map.of("array", new String[]{tooLong}), Map.of("number", Double.NaN));
        for (var patch : candidates) {
            List<ComponentConfiguration> update = List.of(new ComponentConfigurationImpl(FIRST, null, patch));
            var creation = new org.eclipse.kura.configuration.ConfigurationRevisionService.Creation(
                    FACTORY, "new.unit", patch);
            assertThrows(Rejected.class, () -> service.applySnapshotImportIfUnchanged(
                    id(), 7, update, List.of(), guards, Map.of()));
            assertThrows(Rejected.class, () -> service.applySnapshotImportIfUnchanged(
                    id(), 7, List.of(), List.of(creation), guards, Map.of()));
        }
        assertEquals(0, service.snapshots);
        assertTrue(service.dispatched.isEmpty());
        assertEquals(guards, service.baseline());
    }

    @Test
    void largeFieldSetRemainsSiteOptIn() throws Exception {
        var service = new ImportFixture();
        service.initializeIntentJournal(data);
        var properties = new HashMap<String,Object>();
        for (int i = 0; i < 4400; i++) properties.put("channel." + i, i);
        var initial = service.baseline();
        List<ComponentConfiguration> updates = List.of(new ComponentConfigurationImpl(FIRST, null, properties));
        assertThrows(Rejected.class, () -> service.applySnapshotImportIfUnchanged(id(), 7, updates, List.of(), initial, Map.of()));
        var field = ConfigurationServiceImpl.class.getDeclaredField("largeRevisionPids");
        field.setAccessible(true);
        field.set(service, Set.of(FACTORY));
        var guards = service.baseline();
        service.applySnapshotImportIfUnchanged(id(), 7, updates, List.of(), guards, Map.of());
        assertEquals(4402, service.readRevision(FIRST).configuration().getConfigurationProperties().size());
    }
}
