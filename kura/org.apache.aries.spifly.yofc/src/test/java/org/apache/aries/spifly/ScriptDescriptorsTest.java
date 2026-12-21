/*******************************************************************************
 * Copyright (c) 2026 Contributors to the Eclipse Foundation
 * SPDX-License-Identifier: EPL-2.0
 ******************************************************************************/
package org.apache.aries.spifly;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import java.io.IOException;
import java.net.URL;
import java.util.Collections;
import java.util.List;

import org.junit.jupiter.api.Test;
import org.osgi.framework.Bundle;
import org.osgi.framework.wiring.BundleWire;
import org.osgi.framework.wiring.BundleWiring;

class ScriptDescriptorsTest {
    private static final String NAME = "javax.script.ScriptEngineFactory";
    private static final String PATH = "META-INF/services/" + NAME;
    private final Bundle bundle = mock(Bundle.class);
    private final BundleWiring wiring = mock(BundleWiring.class);

    private URL descriptor(String host, int port) {
        URL url = mock(URL.class);
        when(url.getProtocol()).thenReturn("bundleresource");
        when(url.getHost()).thenReturn(host);
        when(url.getPath()).thenReturn("/" + PATH);
        when(url.toExternalForm()).thenReturn("bundleresource://" + host + ":" + port + "/" + PATH);
        return url;
    }

    private void configure() {
        when(this.bundle.getSymbolicName()).thenReturn("org.eclipse.kura.script.provider");
        when(this.bundle.getBundleId()).thenReturn(8L);
        when(this.bundle.adapt(BundleWiring.class)).thenReturn(this.wiring);
        when(this.wiring.isCurrent()).thenReturn(true);
    }

    @Test
    void usesOnlyTheExpectedLocalResourcesInClassPathOrder() throws Exception {
        configure();
        var root = descriptor("8.fwk", 0);
        var js = descriptor("8.fwk", 2);
        var groovy = descriptor("8.fwk", 14);
        var foreign = descriptor("80.fwk", 14);
        var all = List.of(root, js, groovy);
        when(this.bundle.getResources(PATH)).thenReturn(Collections.enumeration(all))
                .thenReturn(Collections.enumeration(List.of(root, js)))
                .thenReturn(Collections.enumeration(List.of(root, js, foreign)))
                .thenReturn(Collections.enumeration(List.of(root, js, root)))
                .thenThrow(new IOException());
        assertEquals(all, ScriptDescriptors.find(this.bundle, List.of(NAME)));
        for (int i = 0; i < 4; i++) { assertNull(ScriptDescriptors.find(this.bundle, List.of(NAME))); }
    }

    @Test
    void legacyDiscoveryForOtherBundlesFragmentsAndDifferentCapabilities() throws Exception {
        assertNull(ScriptDescriptors.find(this.bundle, List.of(NAME)));
        configure();
        assertNull(ScriptDescriptors.find(this.bundle, List.of()));
        assertNull(ScriptDescriptors.find(this.bundle, List.of(NAME, "other")));
        when(this.wiring.getProvidedWires("osgi.wiring.host")).thenReturn(List.of(mock(BundleWire.class)));
        assertNull(ScriptDescriptors.find(this.bundle, List.of(NAME)));
        verify(this.bundle, never()).getResources(anyString());
    }
}
