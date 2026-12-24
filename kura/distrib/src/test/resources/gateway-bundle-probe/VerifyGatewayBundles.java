/*
 * Copyright (c) 2026 YOFC IOT and others
 * SPDX-License-Identifier: EPL-2.0
 */

import java.io.IOException;
import java.io.StringReader;
import java.io.StringWriter;
import java.io.Writer;
import java.lang.reflect.InvocationTargetException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.SecureRandom;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.Map;

import javax.xml.namespace.QName;
import javax.xml.transform.Source;
import javax.xml.transform.stream.StreamSource;

import org.eclipse.osgi.launch.Equinox;
import org.osgi.framework.Bundle;
import org.osgi.framework.BundleException;
import org.osgi.framework.Constants;
import org.osgi.framework.FrameworkEvent;
import org.osgi.framework.namespace.PackageNamespace;
import org.osgi.framework.wiring.BundleRevision;
import org.osgi.framework.wiring.BundleWiring;
import org.osgi.framework.wiring.FrameworkWiring;

/**
 * Resolve the actual Linux gateway plugins, including native fragments, on the target architecture.
 * Run with only the gateway's org.eclipse.osgi JAR on the class path. No application bundle is started.
 */
public final class VerifyGatewayBundles {
    private VerifyGatewayBundles() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 1) {
            throw new IllegalArgumentException("Expected the extracted Linux gateway plugins directory");
        }
        Path plugins = Path.of(args[0]).toRealPath();
        Path storage = Files.createTempDirectory("kura-resolver-");
        var framework = new Equinox(Map.of(Constants.FRAMEWORK_STORAGE, storage.toString()));
        try {
            framework.init();
            Map<String, Bundle> bundles = install(framework, plugins);
            resolve(framework, bundles);
            verifyBinding(bundles);
            verifyJackson(bundles);
        } finally {
            framework.stop();
            if (framework.waitForStop(10000).getType() != FrameworkEvent.STOPPED) {
                throw new IllegalStateException("Equinox did not stop");
            }
            try (var files = Files.walk(storage)) {
                for (Path path : files.sorted(Comparator.reverseOrder()).toList()) {
                    Files.delete(path);
                }
            }
        }
    }

    private static Map<String, Bundle> install(Equinox framework, Path plugins)
            throws IOException, BundleException {
        var bundles = new LinkedHashMap<String, Bundle>();
        // The same JAR can be staged in multiple start levels. The launcher loads it only once.
        var inputs = new LinkedHashMap<Path, Path>();
        try (var files = Files.walk(plugins, 2)) {
            for (var jar : files.filter(Files::isRegularFile)
                    .filter(p -> plugins.relativize(p).getNameCount() == 2)
                    .filter(p -> p.toString().endsWith(".jar")).sorted().toList()) {
                Path previous = inputs.putIfAbsent(jar.getFileName(), jar);
                if (previous != null) {
                    if (Files.mismatch(jar, previous) != -1) {
                        throw new IllegalStateException("Conflicting plugins " + jar + " and " + previous);
                    }
                    continue;
                }
                Bundle bundle = framework.getBundleContext().installBundle(jar.toUri().toString());
                String name = bundle.getSymbolicName();
                if (bundles.putIfAbsent(name, bundle) != null) {
                    throw new IllegalStateException("Duplicate bundle " + name);
                }
            }
        }
        return bundles;
    }

    private static void resolve(Equinox framework, Map<String, Bundle> bundles) {
        FrameworkWiring wiring = framework.adapt(FrameworkWiring.class);
        if (!wiring.resolveBundles(bundles.values())) {
            for (Bundle bundle : bundles.values()) {
                if (bundle.getState() == Bundle.INSTALLED) {
                    System.err.println("Unresolved " + bundle);
                    bundle.adapt(BundleRevision.class).getDeclaredRequirements(null).stream()
                            .filter(r -> !"optional".equals(r.getDirectives().get("resolution")))
                            .filter(r -> wiring.findProviders(r).isEmpty()).forEach(System.err::println);
                }
            }
            throw new IllegalStateException("Gateway has unresolved bundles");
        }
        System.out.println("Resolved " + bundles.size() + " gateway bundles on " + System.getProperty("os.arch"));
    }

    private static Bundle required(Map<String, Bundle> bundles, String name) {
        Bundle result = bundles.get(name);
        if (result == null) {
            throw new IllegalStateException("Missing gateway bundle " + name);
        }
        return result;
    }

    private static void verifyBinding(Map<String, Bundle> bundles) throws Exception {
        final String namespace = PackageNamespace.PACKAGE_NAMESPACE;
        for (Bundle bundle : bundles.values()) {
            for (var cap : bundle.adapt(BundleRevision.class).getDeclaredCapabilities(namespace)) {
                String pkg = (String) cap.getAttributes().get(namespace);
                if (pkg.equals("javax.xml.bind") || pkg.startsWith("javax.xml.bind.")) {
                    throw new IllegalStateException("Unexpected legacy JAXB provider " + bundle);
                }
            }
        }
        Bundle api = required(bundles, "jakarta.xml.bind-api");
        Bundle runtime = required(bundles, "com.sun.xml.bind.jaxb-osgi");
        Bundle jersey = required(bundles, "org.glassfish.jersey.media.jersey-media-jaxb");
        Class<?> context = api.loadClass("jakarta.xml.bind.JAXBContext");
        if (runtime.loadClass(context.getName()) != context || jersey.loadClass(context.getName()) != context) {
            throw new IllegalStateException("Jersey and the JAXB runtime must share the gateway's binding API");
        }
        // Limit service discovery to the packaged provider for this round trip.
        Thread thread = Thread.currentThread();
        ClassLoader saved = thread.getContextClassLoader();
        try {
            thread.setContextClassLoader(runtime.adapt(BundleWiring.class).getClassLoader());
            Object ctx = context.getMethod("newInstance", Class[].class)
                    .invoke(null, (Object) new Class<?>[] { String.class });
            Class<?> element = api.loadClass("jakarta.xml.bind.JAXBElement");
            String value = "kura <asset> & 网关";
            Object sample = element.getConstructor(QName.class, Class.class, Object.class)
                    .newInstance(new QName("probe"), String.class, value);
            Object writer = context.getMethod("createMarshaller").invoke(ctx);
            StringWriter xml = new StringWriter();
            api.loadClass("jakarta.xml.bind.Marshaller").getMethod("marshal", Object.class, Writer.class)
                    .invoke(writer, sample, xml);
            Object reader = context.getMethod("createUnmarshaller").invoke(ctx);
            Object result = api.loadClass("jakarta.xml.bind.Unmarshaller")
                    .getMethod("unmarshal", Source.class, Class.class)
                    .invoke(reader, new StreamSource(new StringReader(xml.toString())), String.class);
            if (!value.equals(element.getMethod("getValue").invoke(result))) {
                throw new IllegalStateException("JAXB round trip failed");
            }
        } finally {
            thread.setContextClassLoader(saved);
        }
        System.out.println("JAXB round trip OK, API " + api.getVersion() + ", runtime " + runtime.getVersion()
                + ", Jersey " + jersey.getVersion());
    }

    private static void verifyJackson(Map<String, Bundle> bundles) throws Exception {
        if (bundles.containsKey("tools.jackson.module.jackson-module-jaxb-annotations")) {
            throw new IllegalStateException("The retired javax.xml.bind adapter is still present");
        }
        Bundle annotations = required(bundles, "com.fasterxml.jackson.core.jackson-annotations");
        Class<?> property = annotations.loadClass("com.fasterxml.jackson.annotation.JsonProperty");
        for (String group : new String[] { "com.fasterxml.jackson", "tools.jackson" }) {
            Bundle library = required(bundles, group + ".core.jackson-databind");
            Bundle core = required(bundles, group + ".core.jackson-core");
            if (library.loadClass(property.getName()) != property
                    || !library.getVersion().equals(core.getVersion())) {
                throw new IllegalStateException("Mismatched Jackson dependencies for " + library);
            }
            roundTrip(library, group + ".databind.json.JsonMapper");
        }
        Bundle jwt = required(bundles, "org.eclipse.kura.core.token.jwt");
        String mapper = "com.fasterxml.jackson.databind.ObjectMapper";
        Bundle databind = required(bundles, "com.fasterxml.jackson.core.jackson-databind");
        if (jwt.loadClass(mapper) != databind.loadClass(mapper)) {
            throw new IllegalStateException("JWT did not bind to the gateway Jackson 2 implementation");
        }
        if (jwt.loadClass("com.auth0.jwt.JWT").getClassLoader() != jwt.adapt(BundleWiring.class).getClassLoader()) {
            throw new IllegalStateException("JWT loaded Auth0 from an external provider");
        }
        verifyToken(jwt);
        Bundle yaml = required(bundles, "tools.jackson.dataformat.jackson-dataformat-yaml");
        roundTrip(yaml, "tools.jackson.dataformat.yaml.YAMLMapper");
        System.out.println("JWT wiring OK, shared annotations " + annotations.getVersion());
    }

    // Load through the private java-jwt JAR. A Maven test class path would mask missing OSGi imports.
    private static void verifyToken(Bundle jwt) throws Exception {
        Class<?> algorithm = jwt.loadClass("com.auth0.jwt.algorithms.Algorithm");
        var generator = java.security.KeyPairGenerator.getInstance("RSA");
        generator.initialize(2048);
        var keys = generator.generateKeyPair();
        var rsa = algorithm.getMethod("RSA256", java.security.interfaces.RSAPublicKey.class,
                java.security.interfaces.RSAPrivateKey.class);
        Object signer = rsa.invoke(null, null, keys.getPrivate());
        Object checker = rsa.invoke(null, keys.getPublic(), null);
        verifySubject(jwt, sign(jwt, signer), checker);
        System.out.println("Embedded JWT RS256 sign and verify round trip OK");

        // Exercise the library without enabling symmetric tokens in the gateway's RSA services.
        var random = new SecureRandom();
        for (int bits : new int[] { 256, 384, 512 }) {
            var hmac = algorithm.getMethod("HMAC" + bits, byte[].class);
            byte[] key = new byte[bits / 8];
            byte[] otherKey = new byte[key.length];
            random.nextBytes(key);
            random.nextBytes(otherKey);
            String token = sign(jwt, hmac.invoke(null, key));
            verifySubject(jwt, token, hmac.invoke(null, key));
            try {
                verifySubject(jwt, token, hmac.invoke(null, otherKey));
                throw new IllegalStateException("HS" + bits + " accepted an unrelated key");
            } catch (InvocationTargetException e) {
                if (!jwt.loadClass("com.auth0.jwt.exceptions.SignatureVerificationException").isInstance(e.getCause())) {
                    throw e;
                }
            }
            System.out.println("Embedded JWT HS" + bits + " sign, verify and reject unrelated key OK");
        }
    }

    private static String sign(Bundle jwt, Object signer) throws Exception {
        Class<?> algorithm = jwt.loadClass("com.auth0.jwt.algorithms.Algorithm");
        Class<?> api = jwt.loadClass("com.auth0.jwt.JWT");
        Class<?> creator = jwt.loadClass("com.auth0.jwt.JWTCreator$Builder");
        Object builder = api.getMethod("create").invoke(null);
        creator.getMethod("withSubject", String.class).invoke(builder, "gateway-probe");
        return (String) creator.getMethod("sign", algorithm).invoke(builder, signer);
    }

    private static void verifySubject(Bundle jwt, String token, Object checker) throws Exception {
        Class<?> algorithm = jwt.loadClass("com.auth0.jwt.algorithms.Algorithm");
        Class<?> api = jwt.loadClass("com.auth0.jwt.JWT");
        Object requirement = api.getMethod("require", algorithm).invoke(null, checker);
        Object verifier = jwt.loadClass("com.auth0.jwt.interfaces.Verification")
                .getMethod("build").invoke(requirement);
        Object decoded = jwt.loadClass("com.auth0.jwt.interfaces.JWTVerifier")
                .getMethod("verify", String.class).invoke(verifier, token);
        Object subject = jwt.loadClass("com.auth0.jwt.interfaces.Payload").getMethod("getSubject").invoke(decoded);
        if (!"gateway-probe".equals(subject)) {
            throw new IllegalStateException("Unexpected JWT subject");
        }
    }

    private static void roundTrip(Bundle bundle, String mapperName) throws Exception {
        Class<?> type = bundle.loadClass(mapperName);
        Object mapper = type.getConstructor().newInstance();
        var sample = Map.of("gateway", "测试", "count", 42, "enabled", true);
        Object text = type.getMethod("writeValueAsString", Object.class).invoke(mapper, sample);
        Object decoded = type.getMethod("readValue", String.class, Class.class).invoke(mapper, text, Map.class);
        if (!sample.equals(decoded)) {
            throw new IllegalStateException("Mapping failed for " + bundle);
        }
        System.out.println("Round trip OK for " + bundle);
    }
}
