package org.eclipse.kura.core.configuration;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

import java.io.IOException;
import java.io.OutputStream;
import java.lang.reflect.InvocationTargetException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import org.eclipse.kura.KuraErrorCode;
import org.eclipse.kura.KuraException;
import org.eclipse.kura.crypto.CryptoService;
import org.eclipse.kura.system.SystemService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

class SnapshotPersistenceTest {
    @TempDir Path directory;
    private static final String XML = "<?xml version=\"1.0\"?><configurations/>";

    private ConfigurationServiceImpl service(Properties properties, CryptoService crypto) {
        var service = new ConfigurationServiceImpl() {
            @Override protected void marshal(OutputStream output, Object value) throws KuraException {
                try { output.write(XML.getBytes(StandardCharsets.UTF_8)); }
                catch (IOException e) { throw KuraException.internalError(e); }
            }
        };
        configure(service, properties, crypto);
        return service;
    }

    private void configure(ConfigurationServiceImpl service, Properties properties, CryptoService crypto) {
        SystemService system = mock(SystemService.class);
        when(system.getProperties()).thenReturn(properties);
        when(system.getKuraSnapshotsDirectory()).thenReturn(directory.toString());
        service.setSystemService(system);
        service.setCryptoService(crypto);
    }

    private static Object invoke(ConfigurationServiceImpl service, String name, Class<?>[] types, Object... arguments)
            throws Exception {
        var method = ConfigurationServiceImpl.class.getDeclaredMethod(name, types);
        method.setAccessible(true);
        try { return method.invoke(service, arguments); }
        catch (InvocationTargetException e) {
            if (e.getCause() instanceof Error error) throw error;
            throw (Exception) e.getCause();
        }
    }

    @ParameterizedTest
    @ValueSource(strings = {"default", "true", "false"})
    void encryptionIsEnabledByDefaultAndCanBeDisabled(String setting) throws Exception {
        var properties = new Properties();
        if (!setting.equals("default")) properties.setProperty("kura.snapshots.encrypt", setting);
        var crypto = mock(CryptoService.class);
        doAnswer(call -> {
            OutputStream output = call.getArgument(0);
            output.write("ENCRYPTED:".getBytes(StandardCharsets.UTF_8));
            return output;
        }).when(crypto).aesEncryptingStream(any(OutputStream.class));
        var configs = new XmlComponentConfigurations();
        configs.setConfigurations(List.of(new ComponentConfigurationImpl("pid", null, Map.of("value", "x"))));
        invoke(service(properties, crypto), "writeSnapshot", new Class<?>[] {long.class, XmlComponentConfigurations.class},
                7L, configs);
        Path snapshot = directory.resolve("snapshot_7.xml");
        var privatePermissions = java.nio.file.attribute.PosixFilePermissions.fromString("rw-------");
        assertEquals(privatePermissions, Files.getPosixFilePermissions(snapshot));
        Files.setPosixFilePermissions(snapshot,
                java.nio.file.attribute.PosixFilePermissions.fromString("rw-r--r--"));
        invoke(service(properties, crypto), "writeSnapshot", new Class<?>[] {long.class, XmlComponentConfigurations.class},
                7L, configs);
        assertEquals(privatePermissions, Files.getPosixFilePermissions(snapshot));
        assertEquals(setting.equals("false") ? XML : "ENCRYPTED:" + XML,
                Files.readString(directory.resolve("snapshot_7.xml")));
        if (setting.equals("false")) verifyNoInteractions(crypto);
        else verify(crypto, times(2)).aesEncryptingStream(any(OutputStream.class));
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void failedWritePreservesPublishedSnapshot(boolean encrypt) throws Exception {
        var properties = new Properties();
        properties.setProperty("kura.snapshots.encrypt", Boolean.toString(encrypt));
        var crypto = mock(CryptoService.class);
        when(crypto.aesEncryptingStream(any())).thenAnswer(call -> call.getArgument(0));
        Path snapshot = directory.resolve("snapshot_7.xml");
        Files.writeString(snapshot, "previous snapshot");
        var service = new ConfigurationServiceImpl() {
            @Override protected void marshal(OutputStream output, Object value) throws KuraException {
                try {
                    output.write(1);
                    output.flush();
                    assertEquals("previous snapshot", Files.readString(snapshot));
                } catch (IOException e) {
                    throw KuraException.internalError(e);
                }
                throw new KuraException(KuraErrorCode.ENCODE_ERROR);
            }
        };
        configure(service, properties, crypto);
        var configs = new XmlComponentConfigurations();
        configs.setConfigurations(List.of());
        assertThrows(KuraException.class, () -> invoke(service, "writeSnapshot",
                new Class<?>[] {long.class, XmlComponentConfigurations.class}, 7L, configs));
        assertEquals("previous snapshot", Files.readString(snapshot));
        try (var entries = Files.list(directory)) {
            assertEquals(List.of(snapshot), entries.toList());
        }
    }

    @Test
    void corruptedNewestSnapshotIsRetainedAndPreviousSnapshotIsLoaded() throws Exception {
        Files.writeString(directory.resolve("snapshot_1.xml"), "valid snapshot");
        Files.writeString(directory.resolve("snapshot_2.xml"), "broken snapshot");
        var expected = new XmlComponentConfigurations();
        expected.setConfigurations(List.of(new ComponentConfigurationImpl("previous.pid", null, Map.of())));
        var service = new ConfigurationServiceImpl() {
            @Override XmlComponentConfigurations loadEncryptedSnapshotFileContent(long id) throws KuraException {
                if (id == 2L) throw new KuraException(KuraErrorCode.DECODER_ERROR);
                return expected;
            }
        };
        var properties = new Properties();
        properties.setProperty("kura.snapshots.encrypt", "false");
        configure(service, properties, mock(CryptoService.class));
        assertEquals(expected.getConfigurations(), invoke(service, "loadLatestSnapshotConfigurations", new Class<?>[0]));
        assertFalse(Files.exists(directory.resolve("snapshot_2.xml")));
        assertEquals("broken snapshot", Files.readString(directory.resolve("snapshot_2.xml.bad")));
        assertEquals("valid snapshot", Files.readString(directory.resolve("snapshot_1.xml")));
    }
    @Test
    void activationCleanupDeletesOnlyInterruptedStages() throws Exception {
        var service = service(new Properties(), mock(CryptoService.class));
        Path stage = Files.createTempFile(directory, ".snapshot-", ".part");
        Path legacy = Files.createFile(directory.resolve("snapshot_42.xml.tmp"));
        Path delta = Files.createFile(directory.resolve("snapshot_42.delta.tmp"));
        for (String saved : List.of("snapshot_42.xml", "snapshot_43.delta", "snapshot_42.xml.bad",
                ".snapshot-customer.part", ".snapshot-42.part.old", "notes.tmp", "snapshot_pid.xml.tmp")) {
            Files.writeString(directory.resolve(saved), "saved");
        }
        Path other = Files.createDirectory(directory.resolve(".snapshot-123.part"));
        Path junction = Files.createSymbolicLink(directory.resolve("snapshot_13.xml.tmp"), directory.resolve("notes.tmp"));
        service.deleteStaleTempSnapshots();
        service.deleteStaleTempSnapshots();
        assertFalse(Files.exists(stage));
        assertFalse(Files.exists(legacy));
        assertFalse(Files.exists(delta));
        assertTrue(Files.isDirectory(other));
        assertTrue(Files.isSymbolicLink(junction));
        try (var remaining = Files.list(directory)) {
            assertEquals(9, remaining.count());
        }
        assertEquals("saved", Files.readString(junction));
    }

    @Test
    void noSnapshotDirectoryAtFirstBootIsAllowed() {
        var service = new ConfigurationServiceImpl();
        SystemService system = mock(SystemService.class);
        when(system.getKuraSnapshotsDirectory()).thenReturn(null, "", directory.resolve("missing").toString());
        service.setSystemService(system);
        for (int i = 0; i < 3; i++) {
            service.deleteStaleTempSnapshots();
        }
        assertFalse(Files.exists(directory.resolve("missing")));
    }

    @Test
    void interruptedSnapshotStreamsEachChunkOnlyOnce() throws Exception {
        var properties = new Properties();
        properties.setProperty("kura.snapshots.encrypt", "false");
        var bytes = new byte[128 * 1024];
        new java.util.Random(42L).nextBytes(bytes);
        var service = new ConfigurationServiceImpl() {
            int marshals;
            @Override protected void marshal(OutputStream output, Object value) throws KuraException {
                assertEquals(1, ++this.marshals);
                try {
                    output.write(bytes, 0, 8192);
                    output.flush();
                    Thread.currentThread().interrupt();
                    output.write(bytes, 8192, bytes.length - 8192);
                    Thread.currentThread().interrupt();
                } catch (IOException e) {
                    throw KuraException.internalError(e);
                }
            }
        };
        configure(service, properties, mock(CryptoService.class));
        var configs = new XmlComponentConfigurations();
        configs.setConfigurations(List.of(new ComponentConfigurationImpl("pid", null, Map.of())));
        try {
            Thread.currentThread().interrupt();
            invoke(service, "writeSnapshot", new Class<?>[] {long.class, XmlComponentConfigurations.class}, 77L, configs);
            assertTrue(Thread.currentThread().isInterrupted());
        } finally {
            Thread.interrupted();
        }
        assertArrayEquals(bytes, Files.readAllBytes(directory.resolve("snapshot_77.xml")));
    }
}
