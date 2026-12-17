/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.util.file;

import java.io.BufferedOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.channels.ClosedByInterruptException;
import java.nio.channels.FileChannel;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;

/**
 * A single-threaded interrupt scope for existing transactions that own a private staging file.
 * Unlike the small-file writer, it keeps only one output buffer, even for a full snapshot. The caller
 * retains responsibility for locking, publishing, syncing the directory and removing the staging file.
 */
public final class StagedFileWrite implements AutoCloseable {
    private boolean interrupted = Thread.interrupted();

    public OutputStream open(Path stage) throws IOException {
        return new BufferedOutputStream(new Stage(stage));
    }

    @Override
    public void close() {
        if (this.interrupted) {
            Thread.currentThread().interrupt();
        }
    }

    private final class Stage extends OutputStream {
        private final Path path;
        private final Object fileKey;
        private FileChannel channel;
        private long offset;

        Stage(Path path) throws IOException {
            this.path = path;
            this.fileKey = identity();
            this.channel = FileChannel.open(path, StandardOpenOption.WRITE, StandardOpenOption.TRUNCATE_EXISTING,
                    LinkOption.NOFOLLOW_LINKS);
        }

        private Object identity() throws IOException {
            var attributes = Files.readAttributes(this.path, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
            if (!attributes.isRegularFile()) {
                throw new IOException("Invalid staging file");
            }
            return attributes.fileKey();
        }

        private void reopen(ClosedByInterruptException interruption) throws IOException {
            StagedFileWrite.this.interrupted = true;
            Thread.interrupted();
            if (this.fileKey == null || !this.fileKey.equals(identity())) {
                throw new IOException("Staging file changed during interrupted write", interruption);
            }
            this.channel = FileChannel.open(this.path, StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS);
        }

        @Override
        public void write(int value) throws IOException {
            write(new byte[] { (byte) value }, 0, 1);
        }

        @Override
        public void write(byte[] bytes, int start, int length) throws IOException {
            var buffer = ByteBuffer.wrap(bytes, start, length);
            while (buffer.hasRemaining()) {
                int position = buffer.position();
                try {
                    this.offset += this.channel.write(buffer, this.offset);
                } catch (ClosedByInterruptException e) {
                    // Reissue just this positional write. Never rerun serialization or a state transition.
                    buffer.position(position);
                    reopen(e);
                }
            }
        }

        @Override
        public void close() throws IOException {
            try {
                while (true) {
                    try {
                        this.channel.force(true);
                        return;
                    } catch (ClosedByInterruptException e) {
                        reopen(e);
                    }
                }
            } finally {
                this.channel.close();
            }
        }
    }
}
