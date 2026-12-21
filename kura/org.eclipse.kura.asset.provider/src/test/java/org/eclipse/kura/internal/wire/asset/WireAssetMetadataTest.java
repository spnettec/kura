/*******************************************************************************
 * Copyright (c) 2026 Contributors to the Eclipse Foundation
 * SPDX-License-Identifier: EPL-2.0
 ******************************************************************************/
package org.eclipse.kura.internal.wire.asset;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import java.net.URI;
import java.nio.file.Path;
import java.util.Collections;
import java.util.List;
import javax.xml.parsers.DocumentBuilderFactory;

import org.eclipse.kura.asset.provider.BaseAssetOCD;
import org.junit.jupiter.api.Test;
import org.osgi.framework.Bundle;
import org.osgi.framework.FrameworkUtil;
import org.w3c.dom.Element;

class WireAssetMetadataTest {
    @Test
    void packagedBaseMetadataDoesNotDeclareWireAssets() throws Exception {
        var file = Path.of("OSGI-INF/metatype/org.eclipse.kura.asset.xml");
        var doc = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(file.toFile());
        var entries = doc.getElementsByTagName("Designate");
        assertEquals(1, entries.getLength());
        var designation = (Element) entries.item(0);
        assertEquals("org.eclipse.kura.asset", designation.getAttribute("pid"));
        assertEquals("org.eclipse.kura.asset", designation.getAttribute("factoryPid"));
    }

    @Test
    void skipOnlyTheStandaloneBaseResourceAndKeepDefinitionsIsolated() throws Exception {
        var bundle = mock(Bundle.class);
        var base = URI.create("file:/OSGI-INF/metatype/org.eclipse.kura.asset.xml").toURL();
        var extension = URI.create("file:/OSGI-INF/metatype/custom.xml").toURL();
        var labels = URI.create("file:/OSGI-INF/l10n/WireAsset_zh.properties").toURL();
        when(bundle.findEntries("OSGI-INF/l10n", "*.properties", false))
                .thenAnswer(call -> Collections.enumeration(List.of(labels)));
        when(bundle.findEntries("OSGI-INF/metatype/", "*.xml", false))
                .thenAnswer(call -> Collections.enumeration(List.of(base)));
        try (var lookup = mockStatic(FrameworkUtil.class)) {
            lookup.when(() -> FrameworkUtil.getBundle(BaseAssetOCD.class)).thenReturn(bundle);
            lookup.when(() -> FrameworkUtil.getBundle(WireAssetOCD.class)).thenReturn(bundle);
            var first = new WireAssetOCD();
            assertEquals(labels, first.getLocaleUrls()[0]);
            int size = first.getAD().size();
            assertTrue(size > 3);
            first.getAD().clear();
            first.getLocaleUrls()[0] = null;
            var other = new WireAssetOCD();
            assertEquals(size, other.getAD().size());
            assertSame(labels, other.getLocaleUrls()[0]);
            verify(bundle, times(2)).findEntries("OSGI-INF/metatype/", "*.xml", false);
            clearInvocations(bundle);
            when(bundle.findEntries("OSGI-INF/metatype/", "*.xml", false))
                    .thenAnswer(call -> Collections.enumeration(List.of(base, extension))).thenReturn(null);
            new WireAssetOCD();
            // Additional descriptors trigger the complete ComponentUtil lookup.
            verify(bundle, times(2)).findEntries("OSGI-INF/metatype/", "*.xml", false);
        }
    }
}
