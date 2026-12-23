/*
 * SPDX-License-Identifier: EPL-2.0
 */
package org.eclipse.equinox.internal.cm;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import java.io.IOException;
import java.io.NotSerializableException;
import java.io.ObjectInputStream;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Dictionary;
import java.util.Hashtable;
import java.util.Map;

import org.eclipse.equinox.internal.cm.reliablefile.ReliableFileInputStream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.osgi.framework.BundleContext;

class FirstGenerationTest {
    @TempDir Path root;

    private ConfigurationStore openStore() {
        var context = mock(BundleContext.class);
        when(context.getDataFile("store")).thenReturn(root.resolve("store").toFile());
        return new ConfigurationStore(mock(ConfigurationAdminFactory.class), context);
    }

    @Test
    void onlyANewStoreSyncsItsParentAndReportsFailure() throws Exception {
        var existing = Files.createDirectory(root.resolve("old"));
        try (var first = mockStatic(FirstGeneration.class, CALLS_REAL_METHODS)) {
            first.when(() -> FirstGeneration.syncDirectory(root)).thenThrow(new IOException("parent sync"));
            assertFalse(FirstGeneration.createStore(existing.toFile()));
            assertThrows(UncheckedIOException.class, () -> FirstGeneration.createStore(root.resolve("new").toFile()));
            first.verify(() -> FirstGeneration.syncDirectory(root), times(1));
        }
    }

    @Test
    void directorySyncFailureKeepsTheVisiblePairAndOriginalToken() throws Exception {
        var store = openStore();
        var config = store.getFactoryConfiguration("wire", null, false, "pending");
        var directory = root.resolve("store");
        try (var first = mockStatic(FirstGeneration.class, CALLS_REAL_METHODS)) {
            first.when(() -> FirstGeneration.syncDirectory(directory)).thenThrow(new IOException("directory sync"));
            var failure = assertThrows(FirstGeneration.PublicationFailure.class,
                    () -> config.update(new Hashtable<>(Map.of("port", 11))));
            assertTrue(failure.marker.isFile());
            assertTrue(Files.isRegularFile(Path.of(failure.marker + ".1")));
        }
        config.update(new Hashtable<>(Map.of("port", 12)));
        try (var paths = Files.list(directory)) {
            assertEquals(1, paths.filter(p -> p.toString().endsWith(".cfg")).count());
        }
        assertEquals(12, openStore().findConfiguration("wire~pending").getProperties().get("port"));
    }

    @Test
    void restartUpdateAndDeleteUseOriginalFormat() throws Exception {
        var store = openStore();
        for (int i = 0; i < 32; i++) {
            var config = store.getFactoryConfiguration("wire", null, false, "port-" + i);
            config.update(new Hashtable<>(Map.of("port", i)));
        }
        try (var paths = Files.list(root.resolve("store"))) {
            var files = paths.toList();
            assertEquals(64, files.size());
            for (Path marker : files) {
                if (!marker.toString().endsWith(".cfg")) { continue; }
                assertEquals(0, Files.size(marker));
                assertTrue(Files.size(Path.of(marker + ".1")) > 0);
                try (var in = new ObjectInputStream(new ReliableFileInputStream(marker.toFile()))) {
                    assertTrue(((Dictionary<?, ?>) in.readObject()).get("port") instanceof Integer);
                }
            }
        }
        var reopened = openStore();
        assertEquals(32, reopened.getFactoryConfigurations("wire").length);
        var c = reopened.findConfiguration("wire~port-3");
        assertEquals(3, c.getProperties().get("port"));
        c.update(new Hashtable<>(Map.of("port", 123)));
        var next = openStore().findConfiguration("wire~port-3");
        assertEquals(123, next.getProperties().get("port"));
        next.delete();
        assertNull(openStore().findConfiguration("wire~port-3"));
    }

    @Test
    void serializationFailureLeavesNoPartialGeneration() throws Exception {
        Path marker = Files.createFile(root.resolve("broken.cfg"));
        assertThrows(NotSerializableException.class, () ->
                FirstGeneration.write(marker.toFile(), new Hashtable<>(Map.of("value", new Object()))));
        try (var paths = Files.list(root)) { assertEquals(0L, paths.count()); }
    }

    @Test
    void publicationCannotReplaceAnExistingGeneration() throws Exception {
        Path marker = Files.createFile(root.resolve("existing.cfg"));
        Path older = Files.writeString(root.resolve("existing.cfg.1"), "existing");
        assertThrows(IOException.class, () ->
                FirstGeneration.write(marker.toFile(), new Hashtable<>(Map.of("value", 6))));
        assertEquals("existing", Files.readString(older));
    }
}
