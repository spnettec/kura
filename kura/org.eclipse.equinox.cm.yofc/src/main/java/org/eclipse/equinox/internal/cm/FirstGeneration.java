/*
 * SPDX-License-Identifier: EPL-2.0
 */
package org.eclipse.equinox.internal.cm;

import java.io.BufferedOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.ObjectOutputStream;
import java.nio.file.Files;
import java.util.Dictionary;

import org.eclipse.equinox.internal.cm.reliablefile.ReliableFileOutputStream;

/** Publish a new CM token without asking ReliableFile to enumerate all its unrelated siblings. */
final class FirstGeneration {

    private FirstGeneration() {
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
                // Equinox appends its checksum, flushes, syncs and closes the temporary file here.
                File complete = stream.closeIntermediateFile();
                Files.move(complete.toPath(), marker.toPath().resolveSibling(marker.getName() + ".1"));
                published = true;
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
