/*******************************************************************************
 * Copyright (c) 2011, 2020 Eurotech and/or its affiliates and others
 * 
 * This program and the accompanying materials are made
 * available under the terms of the Eclipse Public License 2.0
 * which is available at https://www.eclipse.org/legal/epl-2.0/
 * 
 * SPDX-License-Identifier: EPL-2.0
 * 
 * Contributors:
 *  Eurotech
 *******************************************************************************/
package org.eclipse.kura.internal.xml.marshaller.unmarshaller;

import java.io.OutputStream;
import java.io.OutputStreamWriter;
import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import javax.xml.stream.XMLOutputFactory;
import javax.xml.stream.XMLStreamConstants;
import javax.xml.stream.XMLStreamException;
import javax.xml.stream.XMLStreamReader;
import javax.xml.stream.XMLStreamWriter;

import org.eclipse.kura.configuration.ComponentConfiguration;
import org.eclipse.kura.crypto.CryptoService;
import org.eclipse.kura.configuration.metatype.AD;
import org.eclipse.kura.configuration.metatype.Icon;
import org.eclipse.kura.configuration.metatype.OCD;
import org.eclipse.kura.configuration.metatype.Option;
import org.eclipse.kura.configuration.metatype.Scalar;
import org.eclipse.kura.core.configuration.ComponentConfigurationImpl;
import org.eclipse.kura.core.configuration.XmlComponentConfigurations;
import org.eclipse.kura.core.configuration.XmlConfigPropertiesAdapted;
import org.eclipse.kura.core.configuration.XmlConfigPropertiesAdapter;
import org.eclipse.kura.core.configuration.XmlConfigPropertyAdapted;
import org.eclipse.kura.core.configuration.XmlConfigPropertyAdapted.ConfigPropertyType;
import org.eclipse.kura.core.configuration.metatype.Tocd;
import org.w3c.dom.Attr;
import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.Node;

public class XmlJavaComponentConfigurationsMapper implements XmlJavaDataMapper {

    private static final String ESF_NAMESPACE_URI = "http://eurotech.com/esf/2.0";
    private static final String CONFIGURATIONS = "configurations";
    private static final String PROPERTIES = "properties";

    private static final String CONFIGURATION_PID = "pid";

    private static final String CONFIGURATIONS_CONFIGURATION = "configuration";
    private static final String CONFIGURATIONS_CONFIGURATION_PROPERTY = "property";
    private static final String CONFIGURATIONS_CONFIGURATION_PROPERTY_NAME = "name";
    private static final String CONFIGURATIONS_CONFIGURATION_PROPERTY_ARRAY = "array";
    private static final String CONFIGURATIONS_CONFIGURATION_PROPERTY_CONTAINER = "container";
    private static final String CONFIGURATIONS_CONFIGURATION_PROPERTY_ENCRYPTED = "encrypted";
    private static final String CONFIGURATIONS_CONFIGURATION_PROPERTY_TYPE = "type";
    private static final String CONFIGURATIONS_CONFIGURATION_PROPERTY_VALUE = "value";

    private final CryptoService cryptoService;

    public XmlJavaComponentConfigurationsMapper() {
        this(null);
    }

    /** Standalone tools supply AES explicitly, without starting an OSGi framework. */
    public XmlJavaComponentConfigurationsMapper(CryptoService cryptoService) {
        this.cryptoService = cryptoService;
    }

    private Document marshallDoc = null;

    // Keep the DOM entry point for offline tools. On the gateway only one component's
    // adapted properties need to be live at once, even for multi-MiB snapshots.
    XmlComponentConfigurations readSnapshot(java.io.InputStream input) throws Exception {
        var factory = javax.xml.stream.XMLInputFactory.newDefaultFactory();
        factory.setProperty(javax.xml.stream.XMLInputFactory.SUPPORT_DTD, false);
        factory.setProperty(javax.xml.stream.XMLInputFactory.IS_SUPPORTING_EXTERNAL_ENTITIES, false);
        factory.setProperty(javax.xml.XMLConstants.ACCESS_EXTERNAL_DTD, "");
        XMLStreamReader r = factory.createXMLStreamReader(input);
        try {
            while (r.next() != XMLStreamConstants.START_ELEMENT) {
                if (r.getEventType() == XMLStreamConstants.DTD) {
                    throw new XMLStreamException("Snapshot DTD is not allowed");
                }
            }
            var result = new XmlComponentConfigurations();
            result.setPasswordEncoding(attribute(r, "passwordEncoding"));
            List<ComponentConfiguration> components = new ArrayList<>();
            while (child(r, CONFIGURATIONS_CONFIGURATION)) {
                components.add(readConfiguration(r, result.hasLogicalPasswords()));
            }
            // Require end of input, including after the closing root tag.
            while (r.hasNext()) { r.next(); }
            result.setConfigurations(components);
            return result;
        } finally {
            r.close();
        }
    }

    // Enter the next matching direct child, skipping entire unrelated subtrees.
    private static boolean child(XMLStreamReader r, String name) throws XMLStreamException {
        int depth = 0;
        while (r.hasNext()) {
            int event = r.next();
            if (event == XMLStreamConstants.START_ELEMENT) {
                if (depth++ == 0 && name.equals(r.getLocalName())
                        && (ESF_NAMESPACE_URI.equals(r.getNamespaceURI())
                                || r.getNamespaceURI() == null && !CONFIGURATIONS_CONFIGURATION.equals(name))) {
                    return true;
                }
            } else if (event == XMLStreamConstants.END_ELEMENT && depth-- == 0) {
                return false;
            }
        }
        throw new XMLStreamException("Incomplete snapshot");
    }

    private static String attribute(XMLStreamReader r, String name) {
        String value = r.getAttributeValue("", name);
        return value == null ? "" : value;
    }

    public ComponentConfiguration paraConfiguration(XMLStreamReader r) throws Exception {
        return readConfiguration(r, false);
    }

    private ComponentConfiguration readConfiguration(XMLStreamReader r, boolean logical) throws Exception {
        String pid = attribute(r, CONFIGURATION_PID);
        var properties = new XmlConfigPropertiesAdapted();
        while (child(r, PROPERTIES)) {
            List<XmlConfigPropertyAdapted> adapted = new ArrayList<>();
            while (child(r, CONFIGURATIONS_CONFIGURATION_PROPERTY)) {
                String name = attribute(r, CONFIGURATIONS_CONFIGURATION_PROPERTY_NAME);
                ConfigPropertyType type = getType(attribute(r, CONFIGURATIONS_CONFIGURATION_PROPERTY_TYPE));
                boolean array = Boolean.parseBoolean(attribute(r, CONFIGURATIONS_CONFIGURATION_PROPERTY_ARRAY));
                boolean encrypted = Boolean.parseBoolean(attribute(r, CONFIGURATIONS_CONFIGURATION_PROPERTY_ENCRYPTED));
                String container = attribute(r, CONFIGURATIONS_CONFIGURATION_PROPERTY_CONTAINER);
                List<String> values = new ArrayList<>();
                while (child(r, CONFIGURATIONS_CONFIGURATION_PROPERTY_VALUE)) {
                    values.add(r.getElementText());
                }
                var value = new XmlConfigPropertyAdapted(name, type, values.toArray(String[]::new));
                value.setArray(array);
                value.setEncrypted(encrypted);
                readContainer(value, container);
                adapted.add(value);
            }
            properties.setProperties(adapted.toArray(XmlConfigPropertyAdapted[]::new));
        }
        var adapter = new XmlConfigPropertiesAdapter(this.cryptoService, logical);
        var result = new ComponentConfigurationImpl(pid, null, adapter.unmarshal(properties));
        result.setLogicalPasswords(logical);
        return result;
    }

    @Override
    public Element marshal(Document doc, Object object) throws Exception {
        this.marshallDoc = doc;
        Element configurations = doc.createElement(ESF_NAMESPACE + ":" + CONFIGURATIONS);
        configurations.setAttributeNS("http://www.w3.org/2000/xmlns/", "xmlns:esf", ESF_NAMESPACE_URI);
        configurations.setAttributeNS("http://www.w3.org/2000/xmlns/", "xmlns:ocd",
                "http://www.osgi.org/xmlns/metatype/v1.2.0");
        doc.appendChild(configurations);

        XmlComponentConfigurations xmlCompConfig = (XmlComponentConfigurations) object;
        if (xmlCompConfig.getPasswordEncoding() != null) {
            configurations.setAttribute("passwordEncoding", xmlCompConfig.getPasswordEncoding());
        }
        List<ComponentConfiguration> configs = xmlCompConfig.getConfigurations();

        if (configs != null) {
            for (ComponentConfiguration config : configs) {
                Element configuration = marshallConfiguration(config);
                configurations.appendChild(configuration);
            }
        }
        return configurations;
    }

    public void marshal(OutputStream outputStream, Object object) throws Exception {
        writeSnapshot(outputStream, (XmlComponentConfigurations) object, true);
    }

    void writeSnapshot(OutputStream outputStream, XmlComponentConfigurations xmlCompConfig, boolean indent)
            throws Exception {
        XMLOutputFactory factory = XMLOutputFactory.newFactory();
        XMLStreamWriter writer = factory.createXMLStreamWriter(new java.io.BufferedWriter(
                new OutputStreamWriter(outputStream, StandardCharsets.UTF_8), 65536));
        XMLStreamWriter xml = indent ? new IndentingXMLStreamWriter(writer) : writer;
        xml.writeStartDocument("UTF-8", "1.0");
        xml.writeStartElement("esf", "configurations", "");
        xml.setPrefix("esf", ESF_NAMESPACE_URI);
        xml.writeNamespace("esf", ESF_NAMESPACE_URI);
        xml.setPrefix("ocd", "http://www.osgi.org/xmlns/metatype/v1.2.0");
        xml.writeNamespace("ocd", "http://www.osgi.org/xmlns/metatype/v1.2.0");
        if (xmlCompConfig.getPasswordEncoding() != null) {
            xml.writeAttribute("passwordEncoding", xmlCompConfig.getPasswordEncoding());
        }
        List<ComponentConfiguration> configs = xmlCompConfig.getConfigurations();
        for (ComponentConfiguration config : configs) {
            String configPid = config.getPid();
            Map<String, Object> configProperty = config.getConfigurationProperties();
            OCD configOCD = config.getDefinition();
            xml.writeStartElement("esf", "configuration", "");
            xml.writeAttribute("pid", configPid);
            if (configOCD != null) {
                if (configOCD instanceof Tocd) {
                    Tocd configTOCD = (Tocd) configOCD;

                    String ocdName = configTOCD.getName();
                    String ocdDescription = configTOCD.getDescription();
                    String ocdID = configTOCD.getId();
                    List<Icon> ocdIcons = configTOCD.getIcon();
                    List<AD> ocdADs = configTOCD.getAD();
                    configTOCD.getAny();
                    configTOCD.getOtherAttributes();
                    xml.writeStartElement("ocd", "OCD", "");
                    if (ocdDescription != null && !ocdDescription.trim().isEmpty()) {
                        xml.writeAttribute("description", ocdDescription);
                    }
                    if (ocdID != null && !ocdID.trim().isEmpty()) {
                        xml.writeAttribute("id", ocdID);
                    }
                    if (ocdName != null && !ocdName.trim().isEmpty()) {
                        xml.writeAttribute("name", ocdName);
                    }
                    if (ocdADs != null) {
                        for (AD ocdAD : ocdADs) {
                            xml.writeStartElement("ocd", "AD", "");
                            marshallAD(ocdAD, xml);
                            xml.writeEndElement();
                        }
                    }

                    if (ocdIcons != null) {
                        for (Icon ocdIcon : ocdIcons) {
                            String iconResource = ocdIcon.getResource();
                            BigInteger iconSize = ocdIcon.getSize();
                            xml.writeStartElement("ocd", "AD", "");
                            if (iconResource != null && !iconResource.trim().isEmpty()) {
                                xml.writeAttribute("resource", iconResource);
                            }
                            if (iconSize != null) {
                                xml.writeAttribute("size", iconSize.toString());
                            }
                            xml.writeEndElement();
                        }
                    }
                    xml.writeEndElement();
                }
            }
            if (configProperty != null) {
                xml.writeStartElement("esf", "properties", "");
                XmlConfigPropertiesAdapter xmlPropAdapter = new XmlConfigPropertiesAdapter(this.cryptoService);
                for (var property : configProperty.entrySet()) {
                    Object value = property.getValue();
                    // Common immutable channel attributes can go straight to StAX. Keep the
                    // adapter responsible for all password, container and legacy encodings.
                    ConfigPropertyType scalar = scalarType(value);
                    if (scalar != null) {
                        xml.writeStartElement("esf", "property", "");
                        xml.writeAttribute("name", property.getKey());
                        xml.writeAttribute("type", getStringValue(scalar));
                        xml.writeStartElement("esf", "value", "");
                        writeValue(xml, value.toString());
                        xml.writeEndElement();
                        xml.writeEndElement();
                    } else {
                        var single = java.util.Collections.singletonMap(property.getKey(), value);
                        for (var adapted : xmlPropAdapter.marshal(single).getProperties()) {
                            writeAdapted(xml, adapted);
                        }
                    }
                }
                xml.writeEndElement();
            }
            xml.writeEndElement();
        }
        xml.writeEndElement();
        xml.writeEndDocument();
        xml.flush();
    }

    private static ConfigPropertyType scalarType(Object value) {
        if (value instanceof String) { return ConfigPropertyType.STRING_TYPE; }
        if (value instanceof Integer) { return ConfigPropertyType.INTEGER_TYPE; }
        if (value instanceof Boolean) { return ConfigPropertyType.BOOLEAN_TYPE; }
        if (value instanceof Long) { return ConfigPropertyType.LONG_TYPE; }
        if (value instanceof Double) { return ConfigPropertyType.DOUBLE_TYPE; }
        if (value instanceof Float) { return ConfigPropertyType.FLOAT_TYPE; }
        if (value instanceof Byte) { return ConfigPropertyType.BYTE_TYPE; }
        if (value instanceof Short) { return ConfigPropertyType.SHORT_TYPE; }
        if (value instanceof Character) { return ConfigPropertyType.CHAR_TYPE; }
        return null;
    }

    private void writeAdapted(XMLStreamWriter xml, XmlConfigPropertyAdapted propertyObj) throws XMLStreamException {
        String name = propertyObj.getName();
        Boolean array = propertyObj.getArray();
        Boolean encrypted = propertyObj.isEncrypted();
        ConfigPropertyType cpt = propertyObj.getType();
        String[] values = propertyObj.getValues();
        boolean hasValue = values != null && values.length > 0;
        if (hasValue) {
            xml.writeStartElement("esf", "property", "");
        } else {
            xml.writeEmptyElement("esf", "property", "");
        }
        if (array) {
            xml.writeAttribute("array", array.toString());
        }
        if (propertyObj.getContainer() != null) {
            xml.writeAttribute(CONFIGURATIONS_CONFIGURATION_PROPERTY_CONTAINER, propertyObj.getContainer().name());
        }
        if (encrypted) {
            xml.writeAttribute("encrypted", encrypted.toString());
        }
        xml.writeAttribute("name", name);
        xml.writeAttribute("type", getStringValue(cpt));
        if (hasValue) {
            for (String value : values) {
                xml.writeStartElement("esf", "value", "");
                writeValue(xml, value);
                xml.writeEndElement();
            }
        }
        if (hasValue) {
            xml.writeEndElement();
        }
    }

    private static void writeValue(XMLStreamWriter xml, String value) throws XMLStreamException {
        // Raw CR is normalized to LF by XML readers. Character references preserve it.
        if (value.indexOf('\r') >= 0) {
            int start = 0;
            for (int i = 0; i < value.length(); i++) {
                if (value.charAt(i) == '\r') {
                    xml.writeCharacters(value.substring(start, i));
                    xml.writeEntityRef("#13");
                    start = i + 1;
                }
            }
            xml.writeCharacters(value.substring(start));
        } else if (!value.contains("]]>") && (value.indexOf('<') >= 0 || value.indexOf('>') >= 0
                || value.indexOf('&') >= 0)) {
            xml.writeCData(value);
        } else {
            xml.writeCharacters(value);
        }
    }

    private void marshallAD(AD ocdAD, XMLStreamWriter xml) throws XMLStreamException {
        String adId = ocdAD.getId();
        String adName = ocdAD.getName();
        Scalar adType = ocdAD.getType();
        Integer adCardinality = ocdAD.getCardinality();
        Boolean adRequired = ocdAD.isRequired();
        String adDefault = ocdAD.getDefault();
        String adDescription = ocdAD.getDescription();
        String adMin = ocdAD.getMin();
        String adMax = ocdAD.getMax();
        List<Option> adOptions = ocdAD.getOption();
        if (adCardinality != null) {
            xml.writeAttribute("cardinality", adCardinality.toString());
        }
        if (adDefault != null) {
            xml.writeAttribute("default", adDefault);
        }
        if (adDescription != null) {
            xml.writeAttribute("description", adDescription);
        }
        if (adId != null) {
            xml.writeAttribute("id", adId);
        }
        if (adName != null) {
            xml.writeAttribute("name", adName);
        }
        if (adRequired != null) {
            xml.writeAttribute("required", adRequired.toString());
        }
        if (adType != null) {
            xml.writeAttribute("type", adType.value());
        }
        if (adMin != null) {
            xml.writeAttribute("min", adMin);
        }
        if (adMax != null) {
            xml.writeAttribute("max", adMax);
        }

        if (adOptions != null) {
            for (Option adOption : adOptions) {
                xml.writeEmptyElement("ocd", "Option", "");
                String label = adOption.getLabel();
                String value = adOption.getValue();
                if (!label.trim().isEmpty()) {
                    xml.writeAttribute("label", label);
                }
                if (!value.trim().isEmpty()) {
                    xml.writeAttribute("value", value);
                }
            }
        }

    }

    @SuppressWarnings("unchecked")
    @Override
    public <T> T unmarshal(Document doc) throws Exception {
        XmlComponentConfigurations xcc = new XmlComponentConfigurations();
        xcc.setPasswordEncoding(doc.getDocumentElement().getAttribute("passwordEncoding"));

        List<ComponentConfiguration> compConfList = new ArrayList<>();
        for (Element configuration : children(doc.getDocumentElement(), CONFIGURATIONS_CONFIGURATION)) {
            ComponentConfiguration cci = parseConfiguration(configuration, xcc.hasLogicalPasswords());
            compConfList.add(cci);
        }
        xcc.setConfigurations(compConfList);
        return (T) xcc;
    }

    //
    // Marshaller's private methods
    //
    private Element marshallConfiguration(ComponentConfiguration config) throws Exception {
        // get ComponentConfigurationImpl Object data
        String configPid = config.getPid();
        Map<String, Object> configProperty = config.getConfigurationProperties();
        OCD configOCD = config.getDefinition();

        // create configuration element
        Element configurationElement = this.marshallDoc
                .createElement(ESF_NAMESPACE + ":" + CONFIGURATIONS_CONFIGURATION);
        Attr propertiesAttribute = this.marshallDoc.createAttribute(CONFIGURATION_PID);
        propertiesAttribute.setNodeValue(configPid);
        configurationElement.setAttributeNode(propertiesAttribute);

        // Add OCD node and marshall definitions
        if (configOCD != null) {
            Element ocd = new XmlJavaMetadataMapper().marshal(this.marshallDoc, configOCD);
            configurationElement.appendChild(ocd);
        }

        // Add properties Node and marshall properties
        if (configProperty != null) {
            Element properties = this.marshallDoc.createElement(ESF_NAMESPACE + ":" + PROPERTIES);
            marshallProperties(configProperty, properties);
            configurationElement.appendChild(properties);
        }

        return configurationElement;
    }

    private void marshallProperties(Map<String, Object> propertyMap, Element properties) throws Exception {
        XmlConfigPropertiesAdapter xmlPropAdapter = new XmlConfigPropertiesAdapter(this.cryptoService);
        XmlConfigPropertiesAdapted configPropAdapted = xmlPropAdapter.marshal(propertyMap);

        XmlConfigPropertyAdapted[] propArray = configPropAdapted.getProperties();
        for (XmlConfigPropertyAdapted propertyObj : propArray) {
            Element property = marshallProperty(propertyObj);
            if (property != null) {
                properties.appendChild(property);
            }
        }
    }

    private Element marshallProperty(XmlConfigPropertyAdapted propertyObj) {
        String name = propertyObj.getName();
        Boolean array = propertyObj.getArray();
        Boolean encrypted = propertyObj.isEncrypted();
        ConfigPropertyType cpt = propertyObj.getType();
        String[] values = propertyObj.getValues();

        if (values != null) {
            Element property = this.marshallDoc
                    .createElement(ESF_NAMESPACE + ":" + CONFIGURATIONS_CONFIGURATION_PROPERTY);
            Attr attName = this.marshallDoc.createAttribute(CONFIGURATIONS_CONFIGURATION_PROPERTY_NAME);
            attName.setNodeValue(name);
            property.setAttributeNode(attName);

            Attr attArray = this.marshallDoc.createAttribute(CONFIGURATIONS_CONFIGURATION_PROPERTY_ARRAY);
            attArray.setNodeValue(array.toString());
            property.setAttributeNode(attArray);

            if (propertyObj.getContainer() != null) {
                property.setAttribute(CONFIGURATIONS_CONFIGURATION_PROPERTY_CONTAINER, propertyObj.getContainer().name());
            }

            Attr attEncrypted = this.marshallDoc.createAttribute(CONFIGURATIONS_CONFIGURATION_PROPERTY_ENCRYPTED);
            attEncrypted.setNodeValue(encrypted.toString());
            property.setAttributeNode(attEncrypted);

            Attr attType = this.marshallDoc.createAttribute(CONFIGURATIONS_CONFIGURATION_PROPERTY_TYPE);

            attType.setNodeValue(getStringValue(cpt));
            property.setAttributeNode(attType);

            for (String value : values) {
                Element valueElem = this.marshallDoc
                        .createElement(ESF_NAMESPACE + ":" + CONFIGURATIONS_CONFIGURATION_PROPERTY_VALUE);
                if (value.indexOf('<') >= 0 || value.indexOf('>') >= 0 || value.indexOf('&') >= 0) {
                    valueElem.appendChild(this.marshallDoc.createCDATASection(value));
                } else {
                    valueElem.setTextContent(value);
                }
                property.appendChild(valueElem);
            }
            return property;
        }
        return null;
    }

    private String getStringValue(ConfigPropertyType type) {
        if (type == null) {
            return "String";
        }
        if (type.equals(ConfigPropertyType.STRING_TYPE)) {
            return "String";
        } else if (type.equals(ConfigPropertyType.LONG_TYPE)) {
            return "Long";
        } else if (type.equals(ConfigPropertyType.DOUBLE_TYPE)) {
            return "Double";
        } else if (type.equals(ConfigPropertyType.FLOAT_TYPE)) {
            return "Float";
        } else if (type.equals(ConfigPropertyType.INTEGER_TYPE)) {
            return "Integer";
        } else if (type.equals(ConfigPropertyType.BYTE_TYPE)) {
            return "Byte";
        } else if (type.equals(ConfigPropertyType.CHAR_TYPE)) {
            return "Char";
        } else if (type.equals(ConfigPropertyType.BOOLEAN_TYPE)) {
            return "Boolean";
        } else if (type.equals(ConfigPropertyType.SHORT_TYPE)) {
            return "Short";
        } else if (type.equals(ConfigPropertyType.PASSWORD_TYPE)) {
            return "Password";
        }
        return "String";
    }

    //
    // Unmarshaller's private methods
    //
    private ComponentConfiguration parseConfiguration(Element configuration, boolean logicalPasswords) throws Exception {
        XmlConfigPropertiesAdapter xmlPropAdapter = new XmlConfigPropertiesAdapter(this.cryptoService, logicalPasswords);

        XmlConfigPropertiesAdapted xmlPropertiesAdapted = new XmlConfigPropertiesAdapted();
        for (Element properties : children(configuration, PROPERTIES)) {
            List<XmlConfigPropertyAdapted> adapted = new ArrayList<>();
            for (Element property : children(properties, CONFIGURATIONS_CONFIGURATION_PROPERTY)) {
                adapted.add(parseProperty(property));
            }
            xmlPropertiesAdapted.setProperties(adapted.toArray(XmlConfigPropertyAdapted[]::new));
        }

        Map<String, Object> propertiesMap = xmlPropAdapter.unmarshal(xmlPropertiesAdapted);

        String pid = configuration.getAttribute(CONFIGURATION_PID);
        ComponentConfigurationImpl result = new ComponentConfigurationImpl(pid, null, propertiesMap);
        result.setLogicalPasswords(logicalPasswords);
        return result;
    }

    private XmlConfigPropertyAdapted parseProperty(Element property) {
        String[] values = children(property, CONFIGURATIONS_CONFIGURATION_PROPERTY_VALUE).stream()
                .map(Element::getTextContent).toArray(String[]::new);

        String name = property.getAttribute(CONFIGURATIONS_CONFIGURATION_PROPERTY_NAME);
        String type = property.getAttribute(CONFIGURATIONS_CONFIGURATION_PROPERTY_TYPE);
        String array = property.getAttribute(CONFIGURATIONS_CONFIGURATION_PROPERTY_ARRAY);
        String encrypted = property.getAttribute(CONFIGURATIONS_CONFIGURATION_PROPERTY_ENCRYPTED);

        ConfigPropertyType cct = getType(type);

        XmlConfigPropertyAdapted xmlProperty = new XmlConfigPropertyAdapted(name, cct, values);
        xmlProperty.setArray(Boolean.parseBoolean(array));
        readContainer(xmlProperty, property.getAttribute(CONFIGURATIONS_CONFIGURATION_PROPERTY_CONTAINER));
        xmlProperty.setEncrypted(Boolean.parseBoolean(encrypted));

        return xmlProperty;
    }

    private static void readContainer(XmlConfigPropertyAdapted property, String container) {
        if (container != null && !container.isEmpty()) {
            property.setContainer(XmlConfigPropertyAdapted.Container.valueOf(container));
        }
    }

    private static List<Element> children(Element parent, String name) {
        List<Element> result = new ArrayList<>();
        for (Node node = parent.getFirstChild(); node != null; node = node.getNextSibling()) {
            if (node instanceof Element child) {
                // The DOM writer and callers using a namespace-unaware builder retain qualified tag names.
                boolean esf = child.getLocalName() == null ? (ESF_NAMESPACE + ":" + name).equals(child.getTagName())
                        : ESF_NAMESPACE_URI.equals(child.getNamespaceURI()) && name.equals(child.getLocalName());
                // Older snapshots also stored unqualified properties and values inside an ESF configuration.
                boolean legacyProperty = !CONFIGURATIONS_CONFIGURATION.equals(name) && child.getNamespaceURI() == null
                        && name.equals(child.getTagName());
                if (esf || legacyProperty) {
                    result.add(child);
                }
            }
        }
        return result;
    }

    private ConfigPropertyType getType(String type) {
        if (type.equals("String")) {
            return ConfigPropertyType.STRING_TYPE;
        } else if (type.equals("Long")) {
            return ConfigPropertyType.LONG_TYPE;
        } else if (type.equals("Double")) {
            return ConfigPropertyType.DOUBLE_TYPE;
        } else if (type.equals("Float")) {
            return ConfigPropertyType.FLOAT_TYPE;
        } else if (type.equals("Integer")) {
            return ConfigPropertyType.INTEGER_TYPE;
        } else if (type.equals("Byte")) {
            return ConfigPropertyType.BYTE_TYPE;
        } else if (type.equals("Char")) {
            return ConfigPropertyType.CHAR_TYPE;
        } else if (type.equals("Boolean")) {
            return ConfigPropertyType.BOOLEAN_TYPE;
        } else if (type.equals("Short")) {
            return ConfigPropertyType.SHORT_TYPE;
        } else if (type.equals("Password")) {
            return ConfigPropertyType.PASSWORD_TYPE;
        }
        return null;
    }
}
