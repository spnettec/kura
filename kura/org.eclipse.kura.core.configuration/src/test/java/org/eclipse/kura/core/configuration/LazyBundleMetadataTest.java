/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.core.configuration;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import java.io.ByteArrayOutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import java.util.ServiceLoader;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.BooleanSupplier;
import java.util.jar.JarEntry;
import java.util.jar.JarOutputStream;
import java.util.jar.Manifest;
import javax.tools.ToolProvider;
import org.eclipse.kura.core.configuration.metatype.Tdesignate;
import org.eclipse.kura.core.configuration.metatype.Tmetadata;
import org.eclipse.kura.core.configuration.metatype.Tobject;
import org.eclipse.kura.core.configuration.metatype.Tocd;
import org.eclipse.kura.core.configuration.util.ComponentUtil;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.osgi.framework.Bundle;
import org.osgi.framework.BundleEvent;
import org.osgi.framework.SynchronousBundleListener;
import org.osgi.framework.Constants;
import org.osgi.framework.FrameworkEvent;
import org.osgi.framework.launch.Framework;
import org.osgi.framework.launch.FrameworkFactory;

/** A bundle with a lazy activation policy waits in STARTING until something loads a class from it. Its XML
 * definitions must be registered all the same: an instance of one of its components can be configured long before
 * anything uses the bundle, and without the definition the configuration service ignores the update. */
class LazyBundleMetadataTest {
    @TempDir Path directory;

    void await(BooleanSupplier condition) throws Exception {
        for (int i = 0; i < 500; i++) { if (condition.getAsBoolean()) { return; } Thread.sleep(10); } fail("metadata event deadline");
    }

    // onBundleRemoved is synchronized. A timeout verifier would hold the service monitor
    // while waiting for the refresh thread to enter the very same method.
    private static Set<Bundle> recordRemovals(ConfigurationServiceImpl service) {
        var removed = ConcurrentHashMap.<Bundle>newKeySet();
        doAnswer(invocation -> {
            removed.add(invocation.getArgument(0));
            return null;
        }).when(service).onBundleRemoved(any(Bundle.class));
        return removed;
    }

    byte[] markerClass() throws Exception {   // a class of the fixture bundles: loading it is "using" the bundle
        Path source = directory.resolve("Marker.java"); Files.writeString(source, "package fixture; public class Marker { }");
        var compiler = ToolProvider.getSystemJavaCompiler(); assertNotNull(compiler, "this test needs a JDK");
        Path classes = directory.resolve("classes"); Files.createDirectories(classes);
        var output = new ByteArrayOutputStream();
        assertEquals(0, compiler.run(null, output, output, "-d", classes.toString(), source.toString()), output.toString());
        return Files.readAllBytes(classes.resolve("fixture/Marker.class"));
    }

    Path bundle(String symbolicName, String activationPolicy, String pid) throws Exception {
        var manifest = new Manifest(); var attributes = manifest.getMainAttributes();
        attributes.putValue("Manifest-Version", "1.0"); attributes.putValue("Bundle-ManifestVersion", "2");
        attributes.putValue("Bundle-SymbolicName", symbolicName); attributes.putValue("Bundle-Version", "1.0.0");
        attributes.putValue("Bundle-ActivationPolicy", activationPolicy);
        Path jar = directory.resolve(symbolicName + ".jar");
        try (var out = new JarOutputStream(Files.newOutputStream(jar), manifest)) {
            out.putNextEntry(new JarEntry("fixture/Marker.class")); out.write(markerClass()); out.closeEntry();
            out.putNextEntry(new JarEntry("OSGI-INF/l10n/fixture.properties")); out.write("name=Fixture\n".getBytes()); out.closeEntry();
            out.putNextEntry(new JarEntry("OSGI-INF/metatype/" + pid + ".xml"));
            out.write(("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<MetaData xmlns=\"http://www.osgi.org/xmlns/metatype/v1.2.0\" localization=\"OSGI-INF/l10n/fixture\">\n"
                    + " <OCD id=\"" + pid + "\" name=\"%name\">\n  <AD id=\"value\" name=\"Value\" type=\"String\" cardinality=\"0\" required=\"false\" default=\"x\"/>\n </OCD>\n"
                    + " <Designate pid=\"" + pid + "\" factoryPid=\"" + pid + "\">\n  <Object ocdref=\"" + pid + "\"/>\n </Designate>\n</MetaData>\n").getBytes());
            out.closeEntry();
        }
        return jar;
    }

    Tmetadata metadata(String pid) {
        var result = new Tmetadata(); var definition = new Tocd(); definition.setId(pid); result.setOCD(definition);
        var designate = new Tdesignate(); designate.setFactoryPid(pid);
        var object = new Tobject(); object.setOcdref(pid); designate.setObject(object); result.setDesignate(designate); return result;
    }

    @Test void waitingLazyBundlesAreRegisteredOnceNotRepeatedWhenActiveAndWithdrawnOnRemoval() throws Exception {
        Framework framework = ServiceLoader.load(FrameworkFactory.class).findFirst().orElseThrow().newFramework(Map.of(Constants.FRAMEWORK_STORAGE, directory.resolve("framework").toString()));
        framework.init(); framework.start(); var context = framework.getBundleContext(); var service = mock(ConfigurationServiceImpl.class);
        var removed = recordRemovals(service);
        var current = new AtomicReference<Map<String,MetadataDefinition>>(Map.of()); var registrations = new ConcurrentHashMap<Bundle, Integer>();
        doAnswer(invocation -> { Bundle bundle = invocation.getArgument(0); current.set(Map.copyOf(invocation.getArgument(1))); registrations.merge(bundle, 1, Integer::sum); return null; })
                .when(service).replaceBundleMetadata(any(), anyMap());
        // The XML parser is an OSGi service that only exists inside a running Kura, and the real tracker hands bundle
        // events to its own thread. On this thread the fixture documents are therefore parsed by hand, which lets
        // the opening scan be checked for content; the event paths can be checked for the fact of registration.
        try (var utility = mockStatic(ComponentUtil.class, CALLS_REAL_METHODS)) {
            utility.when(() -> ComponentUtil.getXmlMetadata(any(Bundle.class))).thenAnswer(invocation -> {
                String pid = ((Bundle) invocation.getArgument(0)).getSymbolicName() + ".factory"; return Map.of(pid, metadata(pid));
            });
            var tracker = new ComponentMetaTypeBundleTracker(context, service);
            try {
                // already waiting when the tracker opens: registered by the opening scan
                var early = context.installBundle(bundle("fixture.early", "lazy", "fixture.early.factory").toUri().toString());
                early.start(Bundle.START_ACTIVATION_POLICY); assertEquals(Bundle.STARTING, early.getState());
                tracker.open();
                assertEquals(1, registrations.get(early)); assertTrue(current.get().get("fixture.early.factory").factory());
                assertEquals(Bundle.STARTING, early.getState());

                // starts waiting after the tracker is open: picked up from the framework's own (synchronous) event
                var late = context.installBundle(bundle("fixture.late", "lazy", "fixture.late.factory").toUri().toString());
                late.start(Bundle.START_ACTIVATION_POLICY); assertEquals(Bundle.STARTING, late.getState());
                await(() -> registrations.containsKey(late)); assertEquals(Bundle.STARTING, late.getState());
                assertEquals(1, registrations.get(late));

                // the first use makes it ACTIVE: not registered a second time
                late.loadClass("fixture.Marker"); assertEquals(Bundle.ACTIVE, late.getState()); Thread.sleep(300);
                assertEquals(1, registrations.get(late));

                // an eager bundle keeps the normal ACTIVE path
                var eager = context.installBundle(bundle("fixture.eager", "eager", "fixture.eager.factory").toUri().toString());
                eager.start(); assertEquals(Bundle.ACTIVE, eager.getState());
                await(() -> registrations.containsKey(eager)); assertEquals(1, registrations.get(eager));

                early.uninstall(); late.uninstall(); eager.uninstall();
                await(() -> removed.contains(early) && removed.contains(late) && removed.contains(eager));
                verify(service).onBundleRemoved(early);
                verify(service).onBundleRemoved(late);
                verify(service).onBundleRemoved(eager);
            } finally { tracker.close(); }
        } finally { framework.stop(); assertNotEquals(FrameworkEvent.WAIT_TIMEDOUT, framework.waitForStop(5000).getType()); }
    }

    @Test void aWaitingBundleThatIsUpdatedIsRegisteredAgainAndOneThatIsRemovedIsWithdrawnOnce() throws Exception {
        Framework framework = ServiceLoader.load(FrameworkFactory.class).findFirst().orElseThrow().newFramework(Map.of(Constants.FRAMEWORK_STORAGE, directory.resolve("framework").toString()));
        framework.init(); framework.start(); var context = framework.getBundleContext(); var service = mock(ConfigurationServiceImpl.class);
        var removed = recordRemovals(service);
        var registrations = new ConcurrentHashMap<Bundle, Integer>();
        doAnswer(invocation -> { registrations.merge((Bundle) invocation.getArgument(0), 1, Integer::sum); return null; }).when(service).replaceBundleMetadata(any(), anyMap());
        var tracker = new ComponentMetaTypeBundleTracker(context, service);
        var accessor = ComponentMetaTypeBundleTracker.class.getDeclaredMethod("waitingLazyListener"); accessor.setAccessible(true);
        var listener = (SynchronousBundleListener) accessor.invoke(tracker);
        assertNotNull(listener, "the tracker must listen for lazy activation");
        try {
            var waiting = context.installBundle(bundle("fixture.waiting", "lazy", "fixture.waiting.factory").toUri().toString());
            waiting.start(Bundle.START_ACTIVATION_POLICY); assertEquals(Bundle.STARTING, waiting.getState());
            tracker.open(); assertEquals(1, registrations.get(waiting));
            listener.bundleChanged(new BundleEvent(BundleEvent.UPDATED, waiting)); await(() -> registrations.get(waiting) >= 2);
            listener.bundleChanged(new BundleEvent(BundleEvent.UNINSTALLED, waiting));
            await(() -> removed.contains(waiting));
            verify(service).onBundleRemoved(waiting);
            waiting.uninstall(); Thread.sleep(300); verify(service, times(1)).onBundleRemoved(waiting);
        } finally { tracker.close(); framework.stop(); assertNotEquals(FrameworkEvent.WAIT_TIMEDOUT, framework.waitForStop(5000).getType()); }
    }
}
