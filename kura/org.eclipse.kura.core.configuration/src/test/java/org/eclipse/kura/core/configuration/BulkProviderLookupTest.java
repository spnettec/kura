/*
 * SPDX-License-Identifier: EPL-2.0
 */
package org.eclipse.kura.core.configuration;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.Mockito.*;

import java.io.OutputStream;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.Set;
import java.util.stream.Collectors;

import org.eclipse.kura.configuration.ComponentConfiguration;
import org.eclipse.kura.configuration.SelfConfiguringComponent;
import org.eclipse.kura.core.configuration.metatype.Tocd;
import org.eclipse.kura.system.SystemService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.osgi.framework.Bundle;
import org.osgi.framework.ServiceReference;

class BulkProviderLookupTest {
    private static final String FIRST = "(kura.service.pid=first.provider)";
    private static final String SECOND = "(kura.service.pid=second.provider)";
    private static final String ALL = "(kura.service.pid=*)";

    @Test
    @SuppressWarnings("unchecked")
    void snapshotRechecksEachLiveServiceInOrderAndReleasesItBeforeTheNext(@TempDir Path directory)
            throws Exception {
        var captured = new ArrayList<XmlComponentConfigurations>();
        try (var core = new ProviderPlanReadBudgetTest.Fixture() {
            @Override protected void marshal(OutputStream output, Object value) {
                captured.add((XmlComponentConfigurations) value);
            }
        }) {
            var system = mock(SystemService.class);
            var settings = new Properties();
            settings.setProperty("kura.snapshots.encrypt", "false");
            when(system.getProperties()).thenReturn(settings);
            when(system.getKuraSnapshotsDirectory()).thenReturn(directory.toString());
            when(system.getKuraSnapshotsCount()).thenReturn(10);
            core.setSystemService(system);
            var calls = new ArrayList<String>();
            var refs = new ArrayList<ServiceReference<?>>();
            var pids = List.copyOf(core.getConfigurableComponentPids());
            assertEquals(2, pids.size());
            for (String pid : pids) {
                var ref = (ServiceReference<SelfConfiguringComponent>) core.bundles
                        .getServiceReferences((String) null, "(kura.service.pid=" + pid + ")")[0];
                refs.add(ref);
                when(ref.getBundle()).thenReturn(mock(Bundle.class));
                when(core.bundles.getService(ref)).thenReturn(() -> {
                    calls.add("read " + pid);
                    return new ComponentConfigurationImpl(pid, new Tocd(), Map.of("order", calls.size()));
                });
                when(core.bundles.ungetService(ref)).thenAnswer(invocation -> calls.add("release " + pid));
            }
            when(core.bundles.getServiceReferences((String) null, ALL))
                    .thenReturn(refs.reversed().toArray(ServiceReference<?>[]::new));
            clearInvocations(core.bundles);
            for (int i = 0; i < 2; i++) {
                core.snapshot();
                var values = captured.get(i).getConfigurations();
                assertEquals(pids, values.stream().map(ComponentConfiguration::getPid).toList());
                for (int j = 0; j < pids.size(); j++) {
                    int index = i * 4 + j * 2;
                    assertEquals("read " + pids.get(j), calls.get(index));
                    assertEquals("release " + pids.get(j), calls.get(index + 1));
                    assertEquals(index + 1, values.get(j).getConfigurationProperties().get("order"));
                }
            }
            assertEquals(8, calls.size());
            verify(core.bundles, times(2)).getServiceReferences((String) null, ALL);
        }
    }

    @Test
    void oneLookupPerPassStillReadsLiveProvidersAndReleasesThem() throws Exception {
        try (var core = new ProviderPlanReadBudgetTest.Fixture()) {
            var first = core.bundles.getServiceReferences((String) null, FIRST)[0];
            var second = core.bundles.getServiceReferences((String) null, SECOND)[0];
            var active = mock(Bundle.class);
            when(first.getBundle()).thenReturn(active);
            when(second.getBundle()).thenReturn(active);
            when(core.bundles.getServiceReferences((String) null, ALL))
                    .thenReturn(new ServiceReference<?>[] { second, first });
            clearInvocations(core.bundles);
            for (int i = 0; i < 2; i++) {
                assertEquals(Set.of("first.provider", "second.provider"), core.getComponentConfigurations().stream()
                        .map(ComponentConfiguration::getPid).collect(Collectors.toSet()));
            }
            verify(core.bundles, times(2)).getServiceReferences((String) null, ALL);
            verify(core.bundles, never()).getServiceReferences((String) null, FIRST);
            verify(core.bundles, never()).getServiceReferences((String) null, SECOND);
            verify(core.bundles, times(2)).ungetService(first);
            verify(core.bundles, times(2)).ungetService(second);
        }
    }

    @Test
    void staleAndMissingRegistrationsUseIndividualLookup() throws Exception {
        try (var core = new ProviderPlanReadBudgetTest.Fixture()) {
            var stale = mock(ServiceReference.class);
            when(stale.getProperty("kura.service.pid")).thenReturn("first.provider");
            when(core.bundles.getServiceReferences((String) null, ALL))
                    .thenReturn(new ServiceReference<?>[] { stale });
            clearInvocations(core.bundles);
            assertEquals(2, core.getComponentConfigurations().size());
            verify(core.bundles).getServiceReferences((String) null, FIRST);
            verify(core.bundles).getServiceReferences((String) null, SECOND);
            verify(core.bundles, never()).getService(stale);
        }
    }
}
