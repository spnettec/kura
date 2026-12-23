/*
 * SPDX-License-Identifier: EPL-2.0
 */
package org.eclipse.equinox.internal.cm;

import java.io.BufferedOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.ObjectOutputStream;
import java.io.UncheckedIOException;
import java.nio.channels.FileChannel;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.Dictionary;

import org.eclipse.equinox.internal.cm.reliablefile.ReliableFileOutputStream;

/** Publish a new CM token without asking ReliableFile to enumerate all its unrelated siblings. */
final class FirstGeneration {

    private FirstGeneration() {
    }

    static boolean createStore(File store) {
        if (!store.mkdir()) {
            return false;
        }
        try {
            syncDirectory(store.toPath().toAbsolutePath().getParent());
        } catch (IOException e) {
            throw new UncheckedIOException("Cannot persist the new CM store directory", e);
        }
        return true;
    }

    static void syncDirectory(Path directory) throws IOException {
        // The Windows provider cannot open directories as FileChannels.
        if (File.separatorChar == '/') {
            try (FileChannel channel = FileChannel.open(directory, StandardOpenOption.READ)) {
                channel.force(true);
            }
        }
    }

    static final class PublicationFailure extends IOException {
        private static final long serialVersionUID = 1L;
        final File marker;

        PublicationFailure(File marker, IOException cause) {
            super("CM generation is visible but its durability is unknown", cause);
            this.marker = marker;
        }
    }

    // The caller just reserved a unique empty .cfg with createTempFile in its own new CM store.
    // ReliableFile always keeps this marker. The first checksummed data file is .cfg.1.
    static void write(File marker, Dictionary<String, Object> properties) throws IOException {
        boolean published = false;
        try {
            ReliableFileOutputStream stream = new ReliableFileOutputStream(marker);
            try {
                // Do not close the ObjectOutputStream: normal close publishes even after serialization failed.
                ObjectOutputStream objects = new ObjectOutputStream(new BufferedOutputStream(stream));
                objects.writeObject(properties);
                objects.flush();
                // Require a successful file sync before exposing the first generation.
                File complete = stream.closeIntermediateFile(true);
                Files.move(complete.toPath(), marker.toPath().resolveSibling(marker.getName() + ".1"));
                published = true;
                try {
                    syncDirectory(marker.toPath().toAbsolutePath().getParent());
                } catch (IOException e) {
                    // This is a live pair. Never delete its marker or allocate another token on retry.
                    throw new PublicationFailure(marker, e);
                }
            } finally {
                if (!published) {
                    stream.abort();
                }
            }
        } finally {
            if (!published) {
                Files.deleteIfExists(marker.toPath());
            }
        }
    }
}
