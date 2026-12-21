/*******************************************************************************
 * Copyright (c) 2026 Contributors to the Eclipse Foundation
 * SPDX-License-Identifier: EPL-2.0
 ******************************************************************************/
package org.apache.aries.spifly;

import java.io.IOException;
import java.net.URL;
import java.util.Collections;
import java.util.List;

import org.osgi.framework.Bundle;
import org.osgi.framework.wiring.BundleWiring;

/** Equinox can look up named descriptors in its indexed bundle class path.
 * Limit this shortcut to the known Kura script layout. A null result means
 * the caller must use the original SPI Fly scan. */
final class ScriptDescriptors {
    private static final String ENGINE = "javax.script.ScriptEngineFactory";
    private static final String PATH = "META-INF/services/" + ENGINE;

    private ScriptDescriptors() { }

    static List<URL> find(Bundle bundle, List<String> services) {
        if (!"org.eclipse.kura.script.provider".equals(bundle.getSymbolicName())
                || !Collections.singletonList(ENGINE).equals(services)) {
            return null;
        }
        try {
            BundleWiring wiring = bundle.adapt(BundleWiring.class);
            if (wiring == null || !wiring.isCurrent() || !wiring.getProvidedWires("osgi.wiring.host").isEmpty()) {
                return null;
            }
            var entries = bundle.getResources(PATH);
            if (entries == null) { return null; }
            List<URL> urls = Collections.list(entries);
            // Root (Python and Wasm), js-scriptengine.jar and groovy-jsr223.jar.
            // Do not consume descriptors from imports, buddies or the parent loader.
            String prefix = bundle.getBundleId() + ".";
            if (urls.size() != 3 || urls.stream().anyMatch(url -> !"bundleresource".equals(url.getProtocol())
                    || !url.getHost().startsWith(prefix) || !("/" + PATH).equals(url.getPath()))
                    || urls.stream().map(URL::toExternalForm).distinct().count() != 3) {
                return null;
            }
            return urls;
        } catch (IOException | IllegalStateException | SecurityException unavailable) {
            return null;
        }
    }
}
