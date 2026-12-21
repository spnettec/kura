/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.internal.xml.marshaller.unmarshaller;

import static org.junit.jupiter.api.Assertions.assertThrows;
import java.io.IOException;
import java.io.OutputStream;
import java.util.List;
import java.util.Map;
import org.eclipse.kura.KuraException;
import org.eclipse.kura.core.configuration.ComponentConfigurationImpl;
import org.eclipse.kura.core.configuration.XmlComponentConfigurations;
import org.junit.jupiter.api.Test;

class SnapshotWriteFailureTest {
    @Test void theDomExportAndStreamCheckpointBothReportAnInterruptedWrite() {
        var service = new XmlMarshallUnmarshallImpl();
        var xml = new XmlComponentConfigurations();
        xml.setConfigurations(List.of(new ComponentConfigurationImpl("PLC-001", null, Map.of("name", "station"))));
        var sink = new OutputStream() {
            @Override public void write(int b) throws IOException { throw new IOException("file limit"); }
        };
        assertThrows(KuraException.class, () -> service.marshal(sink, xml));
        xml.setPasswordEncoding(XmlComponentConfigurations.LOGICAL_PASSWORD_ENCODING);
        assertThrows(KuraException.class, () -> service.marshal(sink, xml));
    }
}
