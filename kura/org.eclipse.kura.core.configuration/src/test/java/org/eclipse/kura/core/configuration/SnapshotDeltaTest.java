/*******************************************************************************
 * Copyright (c) 2026 Contributors to the Eclipse Foundation
 * SPDX-License-Identifier: EPL-2.0
 ******************************************************************************/
package org.eclipse.kura.core.configuration;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Collection;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.atomic.AtomicReference;
import org.eclipse.kura.KuraException;
import org.eclipse.kura.configuration.Password;
import org.eclipse.kura.system.SystemService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class SnapshotDeltaTest {
    @TempDir Path dir;

    private XmlComponentConfigurations xml(Map<String, Object> values) {
        var xml = new XmlComponentConfigurations();
        xml.setPasswordEncoding(XmlComponentConfigurations.LOGICAL_PASSWORD_ENCODING);
        xml.setConfigurations(List.of(new ComponentConfigurationImpl("asset", null, values)));
        return xml;
    }

    private SnapshotDelta.Head seed(Map<String, Object> values) throws IOException {
        Path file = Files.writeString(this.dir.resolve("snapshot_1.xml"), "fixture");
        return SnapshotDelta.checkpoint(1, SnapshotDelta.hash(file), xml(values));
    }

    @Test
    void onlyExactlyEqualScalarPropertiesMayUseTheOwnedBase() throws Exception {
        var live = new HashMap<String, Object>(Map.of("flag", true, "text", "x", "number", 3));
        var head = seed(live);
        var matching = head.unchangedScalars("asset", live);
        assertSame(head.base().get("asset"), matching);
        assertNotSame(live, matching);
        live.put("number", 3L);
        assertNull(head.unchangedScalars("asset", live));
        live.remove("number");
        live.put("new", 3);
        assertNull(head.unchangedScalars("asset", live));
        assertEquals(3, matching.get("number"));
        assertNull(head.unchangedScalars("unknown", live));
        for (var value : List.of(new Password("stored"), new String[] { "x" }, List.of("x"))) {
            var source = new HashMap<String, Object>(Map.of("typed", value));
            assertNull(seed(source).unchangedScalars("asset", source));
        }
    }

    @Test
    void returningToBaseClearsAnOlderOverlayAndNewProviderEditsAreStillObserved() throws Exception {
        var head = seed(Map.of("x", 1));
        var encoded = new AtomicReference<XmlComponentConfigurations>();
        var first = write(head, 2, 4, Map.of("x", 2), encoded);
        var live = new HashMap<String, Object>(Map.of("x", 1));
        var matched = first.next().unchangedScalars("asset", live);
        assertNotNull(matched);
        var second = write(first.next(), 3, 4, matched, encoded);
        assertTrue(encoded.get().getConfigurations().isEmpty());
        assertEquals(1, second.next().detached("asset", 3).getConfigurationProperties().get("x"));
        live.put("x", 3);
        assertNull(second.next().unchangedScalars("asset", live));
        write(second.next(), 4, 4, live, encoded);
        assertEquals(3, encoded.get().getConfigurations().getFirst().getConfigurationProperties().get("x"));
    }

    @Test
    void fallingBackToXmlDetachesTheOldCheckpointBeforeEncodingEvenOnFailure() throws Exception {
        var head = seed(Map.of("x", 1));
        var live = new HashMap<String, Object>(Map.of("x", 1));
        var asset = new ComponentConfigurationImpl("asset", null, live);
        var added = new ComponentConfigurationImpl("new.pid", null, Map.of("state", true));
        var core = new Reader(this.dir, head) {
            @Override
            protected void marshal(java.io.OutputStream output, Object value) throws KuraException {
                var views = ((XmlComponentConfigurations) value).getConfigurations();
                assertEquals(2, views.size());
                var first = views.getFirst().getConfigurationProperties();
                assertNotSame(live, first);
                assertNotSame(head.base().get("asset"), first);
                first.put("x", 9);
                throw KuraException.internalError(new IOException("encoder failed"));
            }
        };
        var save = ConfigurationServiceImpl.class.getDeclaredMethod("saveSnapshot", Collection.class, Collection.class);
        save.setAccessible(true);
        var failure = assertThrows(java.lang.reflect.InvocationTargetException.class,
                () -> save.invoke(core, List.of(asset, added), List.of(added)));
        assertInstanceOf(KuraException.class, failure.getCause());
        assertEquals(Map.of("x", 1), live);
        assertEquals(Map.of("x", 1), head.base().get("asset"));
        assertEquals(Set.of(1L), core.getSnapshots());
        head.verify(this.dir);
    }

    private SnapshotDelta.Write write(SnapshotDelta.Head head, long id, int interval, Map<String, Object> values,
            AtomicReference<XmlComponentConfigurations> encoded) throws Exception {
        var result = head.prepare(id, interval, xml(values), (out, changes) -> {
            encoded.set(changes);
            try { out.write(42); } catch (IOException e) { throw new AssertionError(e); }
        });
        if (result != null) { Files.write(SnapshotDelta.path(this.dir, id), result.bytes()); }
        return result;
    }

    @Test
    void firstDeltaUsesExactlyThePublishedCheckpointEvenWhenInputsChange() throws Exception {
        var ports = new int[] { 1, 2 };
        var password = new Password("original");
        var source = xml(Map.of("ports", ports, "secret", password));
        var frozen = new SnapshotDelta.Checkpoint(source);
        ports[0] = 9;
        password.getPassword()[0] = 'X';
        try (var raw = Files.newOutputStream(this.dir.resolve("snapshot_7.xml"))) {
            frozen.write(raw, source, (out, document) -> {
                var properties = document.getConfigurations().getFirst().getConfigurationProperties();
                assertArrayEquals(new int[] { 1, 2 }, (int[]) properties.get("ports"));
                assertEquals("original", properties.get("secret").toString());
                assertDoesNotThrow(() -> { out.write(65); out.write(new byte[] { 66, 67 }); });
            });
        }
        var head = frozen.published(7);
        head.verify(this.dir);
        var encoded = new AtomicReference<XmlComponentConfigurations>();
        var first = write(head, 8, 4, Map.of("ports", ports, "secret", new Password("original")), encoded);
        assertEquals(7, first.next().baseId());
        assertEquals(1, first.next().distance());
        assertEquals(Set.of("ports"), encoded.get().getConfigurations().getFirst().getConfigurationProperties().keySet());
        Files.writeString(this.dir.resolve("snapshot_7.xml"), "ABD");
        assertThrows(IOException.class, () -> first.next().verify(this.dir));
    }

    @Test
    void detachedMapsAreReusedButMutableMembersRemainIsolated() throws Exception {
        var password = new Password("original");
        var channels = new int[] { 1, 2 };
        var vector = new java.util.Vector<>(List.of("first"));
        var incoming = Map.<String, Object>of("password", password, "channels", channels, "vector", vector);
        var detached = new java.util.HashMap<>(incoming);
        var head = new SnapshotDelta.Checkpoint(xml(detached), true).published(9);
        assertSame(detached, head.base().get("asset"));
        assertSame(password, incoming.get("password"));
        password.getPassword()[0] = 'X';
        channels[0] = 9;
        vector.clear();
        var exported = head.excluding(Set.of()).getConfigurations().getFirst().getConfigurationProperties();
        assertEquals("original", exported.get("password").toString());
        assertArrayEquals(new int[] { 1, 2 }, (int[]) exported.get("channels"));
        assertEquals(List.of("first"), exported.get("vector"));
        ((int[]) exported.get("channels"))[0] = 5;
        assertArrayEquals(new int[] { 1, 2 }, (int[]) detached.get("channels"));
    }

    @Test
    void ambiguousOrLegacyXmlCannotSeedTheNextDelta() throws Exception {
        var invalid = xml(Map.of("x", 2));
        var one = invalid.getConfigurations().getFirst();
        invalid.setConfigurations(List.of(one, one));
        var checkpoint = new SnapshotDelta.Checkpoint(invalid);
        checkpoint.write(java.io.OutputStream.nullOutputStream(), invalid, (out, full) -> assertSame(invalid, full));
        assertNull(checkpoint.published(7));
        var legacy = xml(Map.of("x", 1));
        legacy.setPasswordEncoding(null);
        assertNull(new SnapshotDelta.Checkpoint(legacy).published(7));
    }

    @Test
    void cumulativeRevertDoesNotNeedPreviousDeltaAndReturnedValuesAreDetached() throws Exception {
        var base = seed(Map.of("x", 0, "y", 0, "secret", new Password("a")));
        var encoded = new AtomicReference<XmlComponentConfigurations>();
        var first = write(base, 2, 3, Map.of("x", 1, "y", 1, "secret", new Password("a")), encoded);
        var mutable = new int[] { 4, 5 };
        write(first.next(), 3, 3, Map.of("x", 0, "y", 1, "secret", new Password("a"), "ports", mutable), encoded);
        assertEquals(Set.of("y", "ports"), encoded.get().getConfigurations().getFirst().getConfigurationProperties().keySet());
        Files.delete(SnapshotDelta.path(this.dir, 2));
        var restored = base.apply(3, SnapshotDelta.read(this.dir, 3), encoded.get());
        mutable[0] = 9;
        var values = restored.excluding(Set.of()).getConfigurations().getFirst().getConfigurationProperties();
        assertEquals(0, values.get("x"));
        assertEquals(1, values.get("y"));
        assertArrayEquals(new int[] { 4, 5 }, (int[]) values.get("ports"));
        ((int[]) values.get("ports"))[0] = 2;
        assertArrayEquals(new int[] { 4, 5 }, (int[]) restored.excluding(Set.of()).getConfigurations().getFirst()
                .getConfigurationProperties().get("ports"));
        assertTrue(restored.excluding(Set.of("asset")).getConfigurations().isEmpty());
        assertNull(write(restored, 4, 3, values, encoded));
    }

    @Test
    void invalidSizeChecksumIdAndReplacedBaseFailClosed() throws Exception {
        var base = seed(Map.of("x", 1));
        var delta = write(base, 2, 4, Map.of("x", 2), new AtomicReference<>());
        Path file = SnapshotDelta.path(this.dir, 2);
        Files.write(SnapshotDelta.path(this.dir, 3), delta.bytes());
        assertThrows(IOException.class, () -> SnapshotDelta.read(this.dir, 3));
        delta.next().verify(this.dir);
        Files.writeString(this.dir.resolve("snapshot_1.xml"), "changed");
        assertThrows(IOException.class, () -> delta.next().verify(this.dir));
        delta.bytes()[60] ^= 1;
        Files.write(file, delta.bytes());
        assertThrows(IOException.class, () -> SnapshotDelta.read(this.dir, 2));
        Files.write(file, new byte[0]);
        assertThrows(IOException.class, () -> SnapshotDelta.read(this.dir, 2));
    }

    @Test
    void deletesLargeChangesAndLegacyFilesUseFullCheckpoint() throws Exception {
        var base = seed(Map.of("x", 1, "y", 2));
        assertNull(write(base, 2, 4, Map.of("x", 1), new AtomicReference<>()));
        assertNull(base.prepare(2, 4, xml(Map.of("x", 1, "y", 3)), (out, changes) -> {
            try { out.write(new byte[4 << 20]); } catch (IOException e) { throw new AssertionError(e); }
        }));
        var legacy = xml(Map.of("x", 1));
        legacy.setPasswordEncoding(null);
        assertNull(SnapshotDelta.checkpoint(1, new byte[32], legacy));
        assertNull(SnapshotDelta.checkpoint(0, new byte[32], xml(Map.of("x", 1))));
        assertEquals(1, SnapshotDelta.interval(null));
        assertEquals(1, SnapshotDelta.interval("1001"));
        assertEquals(4, SnapshotDelta.interval("4"));
    }

    @Test
    void retentionChecksEachCompleteFrameEvenWhenReusingALargerBuffer() throws Exception {
        var base = seed(Map.of("x", 1));
        var reader = new SnapshotDelta.RetainedBases();
        Path file = SnapshotDelta.path(this.dir, 2);
        // Include an exact power of two, a growing frame and a much smaller one.
        for (int length : new int[] { 65536, 65537, 4 * 1024 * 1024, 93 }) {
            var frame = base.prepare(2, 4, xml(Map.of("x", 2)), (out, changes) -> {
                try { out.write(new byte[length - 92]); } catch (IOException e) { throw new AssertionError(e); }
            });
            assertEquals(length, frame.bytes().length);
            Files.write(file, frame.bytes());
            assertEquals(1, reader.read(this.dir, 2));
            assertEquals(SnapshotDelta.read(this.dir, 2).baseId(), reader.read(this.dir, 2));
            frame.bytes()[length - 33] ^= 1;
            Files.write(file, frame.bytes());
            assertThrows(IOException.class, () -> reader.read(this.dir, 2));
        }
        Files.write(file, new byte[92]);
        assertThrows(IOException.class, () -> reader.read(this.dir, 2));
        try (var channel = java.nio.channels.FileChannel.open(file, java.nio.file.StandardOpenOption.WRITE)) {
            channel.position(4 * 1024 * 1024);
            channel.write(java.nio.ByteBuffer.wrap(new byte[1]));
        }
        assertThrows(IOException.class, () -> reader.read(this.dir, 2));
    }

    @Test
    void retentionRejectsAFrameThatMovedOrBecameALink() throws Exception {
        var base = seed(Map.of("x", 1));
        write(base, 2, 4, Map.of("x", 2), new AtomicReference<>());
        var reader = new SnapshotDelta.RetainedBases();
        Path file = SnapshotDelta.path(this.dir, 2);
        Path moved = Files.move(file, SnapshotDelta.path(this.dir, 3));
        assertThrows(IOException.class, () -> reader.read(this.dir, 3));
        if (java.io.File.separatorChar == '/') {
            Files.createSymbolicLink(file, moved);
            assertThrows(IOException.class, () -> reader.read(this.dir, 2));
        }
    }

    @Test
    void retentionKeepsAllCandidateXmlIfALaterDeltaIsCorrupt() throws Exception {
        var base = seed(Map.of("x", 1));
        var expired = write(base, 2, 4, Map.of("x", 2), new AtomicReference<>());
        Files.writeString(this.dir.resolve("snapshot_3.xml"), "independent");
        write(expired.next(), 4, 4, Map.of("x", 4), new AtomicReference<>());
        var last = write(base, 5, 4, Map.of("x", 5), new AtomicReference<>());
        Path delta = SnapshotDelta.path(this.dir, 5);
        Files.write(delta, new byte[] { 1, 2, 3 });
        var core = new ConfigurationServiceImpl();
        var system = mock(SystemService.class);
        when(system.getKuraSnapshotsDirectory()).thenReturn(this.dir.toString());
        when(system.getKuraSnapshotsCount()).thenReturn(2);
        core.setSystemService(system);
        var gc = ConfigurationServiceImpl.class.getDeclaredMethod("garbageCollectionOldSnapshots");
        gc.setAccessible(true);
        gc.invoke(core);
        // Even with no snapshot zero, a corrupt retained overlay may need either XML.
        assertEquals(Set.of(1L, 3L, 4L, 5L), core.getSnapshots());
        Files.write(delta, last.bytes());
        gc.invoke(core);
        assertEquals(Set.of(1L, 4L, 5L), core.getSnapshots());
        Files.writeString(this.dir.resolve("snapshot_6.xml"), "newer");
        gc.invoke(core);
        assertEquals(Set.of(1L, 5L, 6L), core.getSnapshots());
        Files.writeString(this.dir.resolve("snapshot_7.xml"), "latest");
        gc.invoke(core);
        assertEquals(Set.of(6L, 7L), core.getSnapshots());
    }

    @Test
    void retentionPinsOnlyTheRequiredBaseAndGuardCannotAdmitAnOlderXml() throws Exception {
        Files.writeString(this.dir.resolve("snapshot_0.xml"), "seed");
        var base = seed(Map.of("x", 1));
        var first = write(base, 2, 4, Map.of("x", 2), new AtomicReference<>());
        write(first.next(), 3, 4, Map.of("x", 3), new AtomicReference<>());
        var core = new ConfigurationServiceImpl();
        var system = mock(SystemService.class);
        when(system.getKuraSnapshotsDirectory()).thenReturn(this.dir.toString());
        when(system.getKuraSnapshotsCount()).thenReturn(2);
        core.setSystemService(system);
        var gc = ConfigurationServiceImpl.class.getDeclaredMethod("garbageCollectionOldSnapshots");
        gc.setAccessible(true);
        gc.invoke(core);
        assertEquals(Set.of(0L, 1L, 3L), core.getSnapshots());
        Path xml = this.dir.resolve("snapshot_1.xml");
        assertThrows(KuraException.class, () -> ControlledRecovery.verifyArtifact(xml,
                HexFormat.of().formatHex(base.baseHash())));
        Files.writeString(this.dir.resolve("snapshot_4.xml"), "new");
        gc.invoke(core);
        assertEquals(Set.of(0L, 4L), core.getSnapshots());
    }

    @Test
    void encryptionConversionChecksAllDependenciesBeforeTouchingAnyXml() throws Exception {
        Path base = Files.writeString(this.dir.resolve("snapshot_1.xml"), "<original/>");
        Files.writeString(SnapshotDelta.path(this.dir, 2), "retained delta");
        Files.writeString(this.dir.resolve("snapshot_3.xml"), "<newest/>");
        var core = new ConfigurationServiceImpl();
        var system = mock(SystemService.class);
        when(system.getKuraSnapshotsDirectory()).thenReturn(this.dir.toString());
        core.setSystemService(system);
        var convert = ConfigurationServiceImpl.class.getDeclaredMethod("encryptPlainSnapshots");
        convert.setAccessible(true);
        var failure = assertThrows(java.lang.reflect.InvocationTargetException.class, () -> convert.invoke(core));
        assertInstanceOf(KuraException.class, failure.getCause());
        assertTrue(failure.getCause().getMessage().contains("Archive the delta history"));
        assertEquals("<original/>", Files.readString(base));
        assertThrows(KuraException.class, () -> core.getSnapshot(2));
    }

    private static class Reader extends ConfigurationServiceImpl {
        final java.util.Properties settings = new java.util.Properties();
        int fallbacks;

        Reader(Path directory, SnapshotDelta.Head current) throws Exception {
            var system = mock(SystemService.class);
            when(system.getProperties()).thenReturn(this.settings);
            when(system.getKuraSnapshotsDirectory()).thenReturn(directory.toString());
            this.settings.setProperty("kura.snapshots.encrypt", "false");
            this.settings.setProperty("kura.snapshots.full.interval", "4");
            setSystemService(system);
            var field = ConfigurationServiceImpl.class.getDeclaredField("snapshotHead");
            field.setAccessible(true);
            field.set(this, current);
        }

        @Override
        XmlComponentConfigurations loadEncryptedSnapshotFileContent(long id) {
            this.fallbacks++;
            var source = new XmlComponentConfigurations();
            source.setPasswordEncoding(XmlComponentConfigurations.LOGICAL_PASSWORD_ENCODING);
            source.setConfigurations(List.of(new ComponentConfigurationImpl("reader", null, Map.of("sid", id))));
            return source;
        }
    }

    @Test
    void snapshotQueriesDoNotLeakMutableCheckpointValuesOrMixBaseAndDelta() throws Exception {
        var base = seed(Map.of("x", 1, "pins", new int[] { 1 }, "password", new Password("A")));
        var delta = write(base, 2, 4,
                Map.of("x", 2, "pins", new int[] { 3 }, "password", new Password("B")), new AtomicReference<>());
        var core = new Reader(this.dir, delta.next());
        assertEquals(List.of("asset"), core.getSnapshotPids(1));
        assertEquals(List.of("asset"), core.getSnapshotPids(2));
        assertThrows(UnsupportedOperationException.class, () -> core.getSnapshotPids(2).clear());
        assertTrue(core.getSnapshotComponent(2, "absent").isEmpty());
        for (int id : new int[] { 1, 2, 1, 2 }) {
            var component = core.getSnapshotComponent(id, "asset").orElseThrow();
            assertTrue(((ComponentConfigurationImpl) component).hasLogicalPasswords());
            var properties = component.getConfigurationProperties();
            assertEquals(id, properties.get("x"));
            assertArrayEquals(new int[] { id == 1 ? 1 : 3 }, (int[]) properties.get("pins"));
            assertArrayEquals(new char[] { id == 1 ? 'A' : 'B' }, ((Password) properties.get("password")).getPassword());
            ((int[]) properties.get("pins"))[0] = 9;
            ((Password) properties.get("password")).getPassword()[0] = 'X';
            properties.clear();
        }
        assertEquals(0, core.fallbacks);
    }

    @Test
    void snapshotQueriesRevalidateEveryFileAndUseTheAuthoritativeReaderAfterReplacement() throws Exception {
        var delta = write(seed(Map.of("x", 1)), 2, 4, Map.of("x", 2), new AtomicReference<>());
        var core = new Reader(this.dir, delta.next());
        assertEquals(List.of("asset"), core.getSnapshotPids(2));
        Path frame = SnapshotDelta.path(this.dir, 2);
        var bytes = Files.readAllBytes(frame);
        var modified = Files.getLastModifiedTime(frame);
        bytes[bytes.length - 1] ^= 1;
        Files.write(frame, bytes);
        Files.setLastModifiedTime(frame, modified);
        assertEquals(List.of("reader"), core.getSnapshotPids(2));
        assertEquals(List.of("asset"), core.getSnapshotPids(1));
        assertTrue(core.getSnapshotComponent(2, "asset").isEmpty());
        bytes[bytes.length - 1] ^= 1;
        Files.write(frame, bytes);
        assertEquals(List.of("asset"), core.getSnapshotPids(2));
        Path xml = this.dir.resolve("snapshot_1.xml");
        modified = Files.getLastModifiedTime(xml);
        Files.writeString(xml, "altered");
        Files.setLastModifiedTime(xml, modified);
        assertEquals(List.of("reader"), core.getSnapshotPids(1));
        assertEquals(List.of("reader"), core.getSnapshotPids(2));
        Files.delete(xml);
        assertEquals(List.of("reader"), core.getSnapshotPids(1));
        assertEquals(5, core.fallbacks);
    }

    @Test
    void digestFollowsTheDecodedXmlEvenWhenAConcurrentRenameReplacesItsPath() throws Exception {
        var xml = Files.writeString(this.dir.resolve("snapshot_1.xml"), "original");
        var earlier = SnapshotDelta.hash(xml);
        var reader = mock(org.eclipse.kura.marshalling.Unmarshaller.class);
        when(reader.unmarshal(any(java.io.InputStream.class), eq(XmlComponentConfigurations.class))).thenAnswer(call -> {
            var replacement = Files.writeString(this.dir.resolve("new.xml"), "replaced");
            Files.move(replacement, xml, java.nio.file.StandardCopyOption.REPLACE_EXISTING);
            var stream = call.getArgument(0, java.io.InputStream.class);
            assertEquals("original", new String(stream.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8));
            return xml(Map.of("source", "original"));
        });
        var decoded = SnapshotDelta.decode(xml, reader);
        assertArrayEquals(earlier, decoded.hash());
        var head = SnapshotDelta.checkpoint(1, decoded.hash(), decoded.configurations());
        assertNotNull(head);
        assertFalse(head.matches(this.dir, 1));
        assertEquals("replaced", Files.readString(xml));
    }

    @Test
    void snapshotQueriesRespectEncryptionSettingsOlderVersionsAndFileKindChanges() throws Exception {
        var core = new Reader(this.dir, seed(Map.of("v", 10)));
        assertEquals(List.of("asset"), core.getSnapshotPids(1));
        core.settings.setProperty("kura.snapshots.encrypt", "true");
        assertEquals(List.of("reader"), core.getSnapshotPids(1));
        core.settings.setProperty("kura.snapshots.encrypt", "false");
        core.settings.remove("kura.snapshots.full.interval");
        assertEquals(List.of("reader"), core.getSnapshotPids(1));
        core.settings.setProperty("kura.snapshots.full.interval", "4");
        assertEquals(19L, core.getSnapshotComponent(19, "reader").orElseThrow().getConfigurationProperties().get("sid"));
        Files.writeString(SnapshotDelta.path(this.dir, 1), "shadowing XML");
        assertEquals(List.of("reader"), core.getSnapshotPids(1));
        assertEquals(List.of("reader"), new Reader(this.dir, null).getSnapshotPids(1));
    }
}
