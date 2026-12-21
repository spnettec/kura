/*
 * SPDX-License-Identifier: EPL-2.0
 */
package org.eclipse.kura.core.configuration;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.Mockito.*;

import java.util.Set;
import java.util.stream.Collectors;

import org.eclipse.kura.configuration.ComponentConfiguration;
import org.junit.jupiter.api.Test;
import org.osgi.framework.Bundle;
import org.osgi.framework.ServiceReference;

class BulkProviderLookupTest {
    private static final String FIRST = "(kura.service.pid=first.provider)";
    private static final String SECOND = "(kura.service.pid=second.provider)";
    private static final String ALL = "(kura.service.pid=*)";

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
