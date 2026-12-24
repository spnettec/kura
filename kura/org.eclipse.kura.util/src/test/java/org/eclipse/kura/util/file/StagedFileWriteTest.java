/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.util.file;

import static org.junit.jupiter.api.Assertions.*;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class StagedFileWriteTest {
    @TempDir Path directory;

    @Test void neverReplayToAReplacedStagingPath() throws Exception {
        Path file = Files.createFile(directory.resolve("stage"));
        try {
            assertThrows(IOException.class, () -> {
                try (var transaction = new StagedFileWrite(); var out = transaction.open(file)) {
                    out.write(1);
                    out.flush();
                    Files.move(file, directory.resolve("first"));
                    Files.writeString(file, "replacement");
                    Thread.currentThread().interrupt();
                    out.write(2);
                }
            });
            assertTrue(Thread.currentThread().isInterrupted());
        } finally {
            Thread.interrupted();
        }
        assertEquals("replacement", Files.readString(file));
    }

    @Test void closeAfterInterruptForcesTheSameFileAndRestoresInterruptStatus() throws Exception {
        Path file = Files.createFile(directory.resolve("stage"));
        try {
            try (var transaction = new StagedFileWrite(); var out = transaction.open(file)) {
                out.write(42);
                out.flush();
                Thread.currentThread().interrupt();
            }
            assertTrue(Thread.currentThread().isInterrupted());
        } finally {
            Thread.interrupted();
        }
        assertArrayEquals(new byte[] { 42 }, Files.readAllBytes(file));
    }

    @Test void rejectsStageLinks() throws Exception {
        Path target = Files.writeString(directory.resolve("other"), "retained");
        Path file = Files.createSymbolicLink(directory.resolve("stage"), target);
        try (var transaction = new StagedFileWrite()) {
            assertThrows(IOException.class, () -> transaction.open(file));
        }
        assertEquals("retained", Files.readString(target));
    }
}
