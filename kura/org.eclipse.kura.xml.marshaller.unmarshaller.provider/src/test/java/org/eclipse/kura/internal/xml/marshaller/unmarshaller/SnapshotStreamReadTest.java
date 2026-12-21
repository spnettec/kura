/*******************************************************************************
 * Copyright (c) 2026 Contributors to the Eclipse Foundation
 * SPDX-License-Identifier: EPL-2.0
 ******************************************************************************/
package org.eclipse.kura.internal.xml.marshaller.unmarshaller;

import static org.junit.jupiter.api.Assertions.*;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.util.List;
import java.util.Map;
import java.util.Vector;
import java.util.concurrent.atomic.AtomicInteger;
import org.eclipse.kura.KuraException;
import org.eclipse.kura.configuration.Password;
import org.eclipse.kura.core.configuration.ComponentConfigurationImpl;
import org.eclipse.kura.core.configuration.XmlComponentConfigurations;
import org.junit.jupiter.api.Test;

class SnapshotStreamReadTest {
    @Test
    void scalarStreamRoundTripsAllWrapperTypesWithLegacyValuesInOrder() throws Exception {
        var service = new XmlMarshallUnmarshallImpl();
        var xml = new XmlComponentConfigurations();
        xml.setPasswordEncoding(XmlComponentConfigurations.LOGICAL_PASSWORD_ENCODING);
        var values = new java.util.LinkedHashMap<String, Object>();
        for (Object value : List.of("a\rb & ]]> <中文", 4, false, 5L, 2.5d, 1.5f, (byte) 6, (short) 7, 'x')) {
            values.put(value.getClass().getSimpleName(), value);
        }
        values.put("ports", new int[] { 3, 4 });
        values.put("last", "");
        xml.setConfigurations(List.of(new ComponentConfigurationImpl("pid", null, values)));
        var bytes = new ByteArrayOutputStream();
        service.marshal(bytes, xml);
        var wire = bytes.toString(java.nio.charset.StandardCharsets.UTF_8);
        var read = service.unmarshal(new ByteArrayInputStream(bytes.toByteArray()), XmlComponentConfigurations.class);
        var actual = read.getConfigurations().getFirst().getConfigurationProperties();
        int last = -1;
        for (var entry : values.entrySet()) {
            int offset = wire.indexOf("name=\"" + entry.getKey() + "\"");
            assertTrue(offset > last);
            last = offset;
            if (entry.getValue() instanceof int[] array) {
                assertArrayEquals(array, (int[]) actual.get(entry.getKey()));
            } else {
                assertEquals(entry.getValue(), actual.get(entry.getKey()), entry.getKey());
            }
        }
    }

    @Test
    void compactOutputCanBeReadByLegacyDomAndNewStreamReaders() throws Exception {
        var service = new XmlMarshallUnmarshallImpl();
        var xml = new XmlComponentConfigurations();
        xml.setPasswordEncoding(XmlComponentConfigurations.LOGICAL_PASSWORD_ENCODING);
        xml.setConfigurations(List.of(new ComponentConfigurationImpl("pid", null, Map.of(
                "code", "<a>]]>&b\r\n", "values", new String[] { "", "<tag>", "中文" },
                "empty", new String[0], "bool", true, "count", 42))));
        var bytes = new ByteArrayOutputStream();
        service.marshal(bytes, xml);
        var factory = javax.xml.parsers.DocumentBuilderFactory.newInstance();
        factory.setNamespaceAware(true);
        var doc = factory.newDocumentBuilder().parse(new ByteArrayInputStream(bytes.toByteArray()));
        XmlComponentConfigurations legacy = new XmlJavaComponentConfigurationsMapper().unmarshal(doc);
        var fresh = service.unmarshal(new ByteArrayInputStream(bytes.toByteArray()), XmlComponentConfigurations.class);
        for (var result : List.of(legacy, fresh)) {
            assertTrue(result.hasLogicalPasswords());
            var values = result.getConfigurations().getFirst().getConfigurationProperties();
            assertEquals("<a>]]>&b\r\n", values.get("code"));
            assertEquals(true, values.get("bool"));
            assertEquals(42, values.get("count"));
            assertArrayEquals(new String[] { "", "<tag>", "中文" }, (String[]) values.get("values"));
            assertArrayEquals(new String[0], (String[]) values.get("empty"));
        }
    }

    @Test
    void passwordsContainersAndCdataKeepTheDomSemantics() throws Exception {
        for (boolean marked : List.of(true, false)) {
            var decrypts = new AtomicInteger();
            var mapper = new XmlJavaComponentConfigurationsMapper(SnapshotPasswordEncodingTest.crypto(decrypts));
            var xml = new XmlComponentConfigurations();
            if (marked) { xml.setPasswordEncoding(XmlComponentConfigurations.LOGICAL_PASSWORD_ENCODING); }
            xml.setConfigurations(List.of(new ComponentConfigurationImpl("asset", null, Map.of(
                    "secret", new Password("aes:keep"), "vector", new Vector<>(List.of("a", "b")),
                    "code", "x < y && y > z\n中文", "numbers", new int[] { 3, 5 }))));
            var bytes = new ByteArrayOutputStream();
            mapper.marshal(bytes, xml);
            var decoded = mapper.readSnapshot(new ByteArrayInputStream(bytes.toByteArray()));
            var config = (ComponentConfigurationImpl) decoded.getConfigurations().getFirst();
            assertEquals(marked, config.hasLogicalPasswords());
            var values = config.getConfigurationProperties();
            assertEquals("aes:keep", values.get("secret").toString());
            assertEquals(marked ? 0 : 1, decrypts.get());
            assertInstanceOf(Vector.class, values.get("vector"));
            assertEquals("x < y && y > z\n中文", values.get("code"));
            assertArrayEquals(new int[] { 3, 5 }, (int[]) values.get("numbers"));
        }
    }

    @Test
    void rejectsTruncationSecondRootUnknownEncodingAndDoctype() {
        var service = new XmlMarshallUnmarshallImpl();
        for (String invalid : List.of("<root>", "<root/><other/>", "<root passwordEncoding='unknown'/>",
                "<!DOCTYPE root [<!ENTITY example 'text'>]><root>&example;</root>")) {
            assertThrows(KuraException.class, () -> service.unmarshal(invalid, XmlComponentConfigurations.class));
        }
    }
}
