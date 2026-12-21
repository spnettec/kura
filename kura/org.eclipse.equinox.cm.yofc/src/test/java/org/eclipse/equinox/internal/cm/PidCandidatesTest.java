/*
 * SPDX-License-Identifier: EPL-2.0
 */
package org.eclipse.equinox.internal.cm;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Hashtable;
import java.util.List;
import java.util.Set;
import java.util.stream.Collectors;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.osgi.framework.BundleContext;
import org.osgi.framework.Filter;
import org.osgi.framework.FrameworkUtil;

class PidCandidatesTest {

    private final ConfigurationStore store = new ConfigurationStore(mock(ConfigurationAdminFactory.class),
            mock(BundleContext.class));

    private ConfigurationImpl create(String pid, String factory) throws Exception {
        ConfigurationImpl c = factory == null ? store.getConfiguration(pid, "?", false)
                : store.getFactoryConfiguration(factory, "?", false, pid);
        Hashtable<String, Object> properties = new Hashtable<>();
        properties.put("label", pid);
        properties.put("service.pid", "spoof");
        properties.put("service.factoryPid", "spoof");
        c.update(properties);
        return c;
    }

    @ParameterizedTest
    @ValueSource(strings = { "(service.pid=base)", "(service.pid=Base)", "(service.pid=asset~one)",
            "(service.factoryPid=asset)", "(|(service.pid=base)(service.pid=base|bundle|1.0.0|file:/a))",
            "(|(service.factoryPid=asset)(service.factoryPid=asset|bundle)(service.factoryPid=asset|bundle|1.0.0))",
            "(|(service.pid=base)(service.factoryPid=asset))", "(service.pid=*)", "(service.pid=ba*)",
            "(service.pid=ba\\*se)", "(service.pid=ba\\(se\\))", "(service.pid=a b)", "(service.pid=spoof)",
            "(service.factoryPid=spoof)", "(service.pid~=BASE)", "(SERVICE.PID=base)",
            "(&(service.factoryPid=asset)(label=one))", "(|(service.pid=base)(&(label=two)(service.pid=*)))",
            "(!(service.pid=base))", "(label=two)" })
    void matchesFullPropertyScan(String expression) throws Exception {
        List<ConfigurationImpl> all = List.of(create("base", null), create("Base", null),
                create("base|bundle|1.0.0|file:/a", null), create("one", "asset"), create("two", "asset"),
                create("three", "asset|bundle"), create("ba*se", null), create("ba(se)", null), create("a b", null));
        Filter filter = FrameworkUtil.createFilter(expression);
        Set<String> expected = all.stream().filter(c -> filter.match(c.getAllProperties(false)))
                .map(ConfigurationImpl::getPid).collect(Collectors.toSet());
        ConfigurationImpl[] found = store.listConfigurations(filter);
        if (expected.isEmpty()) {
            assertNull(found);
        } else {
            assertEquals(expected, Arrays.stream(found).map(ConfigurationImpl::getPid).collect(Collectors.toSet()));
            assertEquals(expected.size(), found.length);
        }
    }

    @Test
    void uninitializedDeletedAndRecreated() throws Exception {
        Filter filter = FrameworkUtil.createFilter("(service.pid=asset~x)");
        store.getFactoryConfiguration("asset", "?", false, "x");
        assertNull(store.listConfigurations(filter));
        ConfigurationImpl old = create("x", "asset");
        assertEquals(old, store.listConfigurations(filter)[0]);
        old.delete();
        assertNull(store.listConfigurations(filter));
        assertEquals(create("x", "asset"), store.listConfigurations(filter)[0]);
    }

    @Test
    void rejectsUnrelatedFactoriesBeforePropertyCopies() throws Exception {
        ConfigurationImpl excluded = mock(ConfigurationImpl.class);
        when(excluded.getFactoryPid(false)).thenReturn("other");
        List<ConfigurationImpl> candidates = new ArrayList<>(List.of(excluded, create("one", "asset")));
        PidCandidates.retain(candidates, FrameworkUtil.createFilter(
                "(|(service.factoryPid=asset)(service.factoryPid=asset|bundle))"));
        assertEquals(1, candidates.size());
        assertEquals("asset~one", candidates.get(0).getPid());
        verify(excluded, never()).getAllProperties(false);
    }
}
