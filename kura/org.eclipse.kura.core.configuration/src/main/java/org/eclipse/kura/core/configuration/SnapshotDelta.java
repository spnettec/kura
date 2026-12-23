/*******************************************************************************
 * Copyright (c) 2026 Contributors to the Eclipse Foundation
 * SPDX-License-Identifier: EPL-2.0
 ******************************************************************************/
package org.eclipse.kura.core.configuration;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.channels.Channels;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.security.DigestInputStream;
import java.security.DigestOutputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

import org.eclipse.kura.KuraException;
import org.eclipse.kura.configuration.ComponentConfiguration;
import org.eclipse.kura.marshalling.Unmarshaller;

/**
 * One immutable XML checkpoint plus ONE cumulative property overlay. Never link
 * deltas to each other. The head and its checkpoint are owned by the service
 * monitor and must not share mutable values with CM or snapshot API callers.
 */
final class SnapshotDelta {
    private static final long MAGIC = 0x4b555241444c5401L; // KURADLT v1
    private static final int HASH = 32;
    private static final int HEADER = 3 * Long.BYTES + Integer.BYTES + HASH;
    private static final int LIMIT = 4 * 1024 * 1024;
    private static final int MAX_CHANGES = 16384;
    private static final int MAX_INTERVAL = 1000;

    private SnapshotDelta() { }

    static int interval(String value) {
        try {
            int n = Integer.parseInt(value);
            return n >= 2 && n <= MAX_INTERVAL ? n : 1;
        } catch (NumberFormatException e) {
            return 1;
        }
    }

    static Path path(Path directory, long id) {
        return directory.resolve("snapshot_" + id + ".delta");
    }

    static Path xml(Path directory, long id) {
        return directory.resolve("snapshot_" + id + ".xml");
    }

    private static MessageDigest digest() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException impossible) {
            throw new AssertionError(impossible);
        }
    }

    record Decoded(XmlComponentConfigurations configurations, byte[] hash) { }

    /** Bind the checkpoint to the bytes the decoder consumed, even across a concurrent rename. */
    static Decoded decode(Path path, Unmarshaller reader) throws IOException, KuraException {
        var checksum = digest();
        try (var input = new DigestInputStream(open(path), checksum)) {
            var xml = reader.unmarshal(input, XmlComponentConfigurations.class);
            return new Decoded(xml, checksum.digest());
        }
    }

    static byte[] hash(Path path) throws IOException {
        MessageDigest hash = digest();
        try (InputStream in = open(path)) {
            byte[] buffer = new byte[65536];
            int length;
            while ((length = in.read(buffer)) != -1) {
                hash.update(buffer, 0, length);
            }
        }
        return hash.digest();
    }

    private static void requireRegular(Path path) throws IOException {
        if (!Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)) {
            throw new IOException("Snapshot is not a regular file: " + path);
        }
    }

    private static InputStream open(Path path) throws IOException {
        requireRegular(path);
        return Files.newInputStream(path, LinkOption.NOFOLLOW_LINKS);
    }

    record Frame(long baseId, int distance, byte[] baseHash, byte[] hash, InputStream payload) { }

    static Frame read(Path directory, long id) throws IOException {
        byte[] data;
        try (InputStream in = open(path(directory, id))) {
            data = in.readNBytes(LIMIT + 1);
        }
        var header = checkedHeader(data, data.length, id);
        return new Frame(header.baseId(), header.distance(), header.baseHash(), digest().digest(data),
                new ByteArrayInputStream(data, HEADER, data.length - HEADER - HASH));
    }

    private record Header(long baseId, int distance, byte[] baseHash) { }

    private static int checkedSize(long size) throws IOException {
        if (size <= HEADER + HASH || size > LIMIT) {
            throw new IOException("Invalid delta size");
        }
        return (int) size;
    }

    private static Header checkedHeader(byte[] data, int length, long id) throws IOException {
        ByteBuffer b = ByteBuffer.wrap(data, 0, checkedSize(length));
        if (b.getLong() != MAGIC || b.getLong() != id) {
            throw new IOException("Unknown delta format or wrong snapshot ID");
        }
        long base = b.getLong();
        int distance = b.getInt();
        if (base <= 0 || base >= id || distance < 1 || distance >= MAX_INTERVAL) {
            throw new IOException("Invalid delta checkpoint");
        }
        byte[] baseHash = new byte[HASH];
        b.get(baseHash);
        byte[] checksum = new byte[HASH];
        b.position(length - HASH).get(checksum);
        MessageDigest hash = digest();
        hash.update(data, 0, length - HASH);
        if (!MessageDigest.isEqual(checksum, hash.digest())) {
            throw new IOException("Delta checksum mismatch");
        }
        return new Header(base, distance, baseHash);
    }

    // One scratch array per retention pass. Check the entire frame on every
    // read, but only expose its base ID. No payload or digest escapes the pass.
    static final class RetainedBases {
        private byte[] scratch = new byte[0];

        long read(Path directory, long id) throws IOException {
            Path file = path(directory, id);
            requireRegular(file);
            try (var channel = Files.newByteChannel(file, StandardOpenOption.READ, LinkOption.NOFOLLOW_LINKS)) {
                int size = checkedSize(channel.size());
                if (this.scratch.length < size) {
                    this.scratch = new byte[Math.min(LIMIT, 2 * Integer.highestOneBit(size - 1))];
                }
                InputStream in = Channels.newInputStream(channel);
                if (in.readNBytes(this.scratch, 0, size) != size || in.read() != -1) {
                    throw new IOException("Delta size changed during retention");
                }
                return checkedHeader(this.scratch, size, id).baseId();
            }
        }
    }

    @FunctionalInterface
    interface Encoder {
        void encode(OutputStream out, XmlComponentConfigurations xml) throws KuraException;
    }

    record Write(byte[] bytes, Head next) { }

    // Bound staging memory even when an edit replaces a large text property.
    private static final class Buffer extends OutputStream {
        final ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        boolean overflow;

        @Override
        public void write(int b) {
            if (this.bytes.size() >= LIMIT) { this.overflow = true; }
            if (!this.overflow) { this.bytes.write(b); }
        }

        @Override
        public void write(byte[] b, int off, int len) {
            if (len > LIMIT - this.bytes.size()) { this.overflow = true; }
            if (!this.overflow) { this.bytes.write(b, off, len); }
        }
    }

    static Head checkpoint(long id, byte[] hash, XmlComponentConfigurations xml) {
        if (id <= 0 || !xml.hasLogicalPasswords()) { return null; }
        Map<String, Map<String, Object>> base = copy(xml);
        return base == null ? null : new Head(id, hash, base, id, hash, 0, Map.of());
    }

    // Freeze mutable CM values before marshalling. Hash the very same bytes sent to the
    // staging file. The caller installs the resulting head only after durable publication.
    static final class Checkpoint {
        private final Map<String, Map<String, Object>> base;
        private final MessageDigest checksum = digest();

        Checkpoint(XmlComponentConfigurations xml) {
            this(xml, false);
        }

        // Ownership transfer is restricted to saveSnapshot's fresh, decoded HashMaps.
        // The maps are private, but arrays, password buffers and collections can still alias CM.
        Checkpoint(XmlComponentConfigurations xml, boolean detached) {
            this.base = xml.hasLogicalPasswords() ? freeze(xml, detached) : null;
        }

        void write(OutputStream raw, XmlComponentConfigurations original, Encoder encoder) throws KuraException {
            if (this.base == null) {
                encoder.encode(raw, original);
                return;
            }
            List<ComponentConfiguration> frozen = new ArrayList<>(this.base.size());
            this.base.forEach((pid, values) -> frozen.add(new ComponentConfigurationImpl(pid, null, values)));
            encoder.encode(new DigestOutputStream(raw, this.checksum), logical(frozen));
        }

        Head published(long id) {
            if (this.base == null || id <= 0) { return null; }
            byte[] hash = this.checksum.digest();
            return new Head(id, hash, this.base, id, hash, 0, Map.of());
        }
    }

    private static Map<String, Map<String, Object>> copy(XmlComponentConfigurations xml) {
        return freeze(xml, false);
    }

    private static Map<String, Map<String, Object>> freeze(XmlComponentConfigurations xml, boolean detached) {
        Map<String, Map<String, Object>> result = new LinkedHashMap<>();
        for (ComponentConfiguration config : xml.getConfigurations()) {
            Map<String, Object> values = config.getConfigurationProperties();
            if (values == null || config.getPid() == null || result.containsKey(config.getPid())) { return null; }
            Map<String, Object> properties = detached ? values : new HashMap<>(values);
            properties.replaceAll((key, value) -> RollbackConvergence.copy(value));
            result.put(config.getPid(), properties);
        }
        return result;
    }

    private static XmlComponentConfigurations logical(List<ComponentConfiguration> values) {
        var xml = new XmlComponentConfigurations();
        xml.setPasswordEncoding(XmlComponentConfigurations.LOGICAL_PASSWORD_ENCODING);
        xml.setConfigurations(values);
        return xml;
    }

    record Head(long baseId, byte[] baseHash, Map<String, Map<String, Object>> base, long id,
            byte[] headHash, int distance, Map<String, Map<String, Object>> overlay) {

        void verify(Path directory) throws IOException {
            if (!MessageDigest.isEqual(this.baseHash, hash(xml(directory, this.baseId)))
                    || this.distance > 0 && !MessageDigest.isEqual(this.headHash, hash(path(directory, this.id)))) {
                throw new IOException("Published snapshot changed on disk");
            }
        }

        Head apply(long sid, Frame frame, XmlComponentConfigurations changes) throws IOException {
            Map<String, Map<String, Object>> patch = copy(changes);
            if (!changes.hasLogicalPasswords() || patch == null || !this.base.keySet().containsAll(patch.keySet())
                    || frame.baseId() != this.baseId || !MessageDigest.isEqual(frame.baseHash(), this.baseHash)) {
                throw new IOException("Invalid delta or mismatched XML checkpoint");
            }
            return new Head(this.baseId, this.baseHash, this.base, sid, frame.hash(), frame.distance(), patch);
        }

        // A base and its cumulative overlay are different historical versions.
        // Check the actual files even when they have not changed size or mtime.
        boolean matches(Path directory, long requested) throws IOException {
            if (requested == this.baseId) {
                return Files.notExists(path(directory, requested), LinkOption.NOFOLLOW_LINKS)
                        && MessageDigest.isEqual(this.baseHash, hash(xml(directory, requested)));
            }
            if (requested != this.id || !Files.notExists(xml(directory, requested), LinkOption.NOFOLLOW_LINKS)) {
                return false;
            }
            verify(directory);
            return true;
        }

        ComponentConfiguration detached(String pid, long requested) {
            if (requested != this.id && requested != this.baseId) { throw new IllegalArgumentException(); }
            var properties = this.base.get(pid);
            if (properties == null) { return null; }
            Map<String, Object> values = new HashMap<>();
            properties.forEach((key, value) -> values.put(key, RollbackConvergence.copy(value)));
            if (requested == this.id) {
                this.overlay.getOrDefault(pid, Map.of()).forEach((key, value) ->
                        values.put(key, RollbackConvergence.copy(value)));
            }
            var config = new ComponentConfigurationImpl(pid, null, values);
            config.setLogicalPasswords(true);
            return config;
        }

        XmlComponentConfigurations excluding(Set<String> present) {
            List<ComponentConfiguration> result = new ArrayList<>();
            this.base.forEach((pid, properties) -> {
                if (present.contains(pid)) { return; }
                result.add(detached(pid, this.id));
            });
            return logical(result);
        }

        // A provider still has to report its current properties on every save. If
        // every field is an identical immutable scalar, use the checkpoint's own
        // map during comparison. Never borrow a provider map or a password buffer.
        Map<String, Object> unchangedScalars(String pid, Map<String, Object> live) {
            if (live == null || live.getClass() != HashMap.class) { return null; }
            var saved = this.base.get(pid);
            if (saved == null || live.size() != saved.size()) { return null; }
            for (var entry : live.entrySet()) {
                Object value = entry.getValue();
                if (!(value instanceof String || value instanceof Boolean || value instanceof Integer
                        || value instanceof Long || value instanceof Double || value instanceof Float
                        || value instanceof Short || value instanceof Byte || value instanceof Character)
                        || !value.equals(saved.get(entry.getKey()))) {
                    return null;
                }
            }
            return saved;
        }

        // Recompare against the checkpoint, including values changed outside the submitted patch.
        // Removing a property or a PID, or changing the PID set, always checkpoints.
        private XmlComponentConfigurations changes(XmlComponentConfigurations full) {
            if (!full.hasLogicalPasswords() || full.getConfigurations().size() != this.base.size()) { return null; }
            var seen = new java.util.HashSet<String>();
            List<ComponentConfiguration> result = new ArrayList<>();
            int count = 0;
            for (var config : full.getConfigurations()) {
                String pid = config.getPid();
                var original = this.base.get(pid);
                var current = config.getConfigurationProperties();
                if (!seen.add(pid) || original == null || current == null) { return null; }
                if (current == original) { continue; } // Already checked against the XML base, not its overlay.
                if (!current.keySet().containsAll(original.keySet())) { return null; }
                Map<String, Object> patch = new HashMap<>();
                for (var entry : current.entrySet()) {
                    Object old = original.get(entry.getKey());
                    Object value = entry.getValue();
                    if (old == null && value == null && original.containsKey(entry.getKey())) { continue; }
                    if (value == null) { return null; }
                    if (old == null || old.getClass() != value.getClass() || !ConfigurationRevision.sameValue(old, value)) {
                        if (++count > MAX_CHANGES) { return null; }
                        patch.put(entry.getKey(), value);
                    }
                }
                if (!patch.isEmpty()) {
                    result.add(new ComponentConfigurationImpl(pid, null, patch));
                }
            }
            return logical(result);
        }

        Write prepare(long sid, int interval, XmlComponentConfigurations full, Encoder encoder)
                throws IOException, KuraException {
            if (sid <= this.id || this.distance + 1 >= interval) { return null; }
            var changes = changes(full);
            if (changes == null) { return null; }
            var buffer = new Buffer();
            DataOutputStream out = new DataOutputStream(buffer);
            out.writeLong(MAGIC);
            out.writeLong(sid);
            out.writeLong(this.baseId);
            out.writeInt(this.distance + 1);
            out.write(this.baseHash);
            encoder.encode(buffer, changes);
            if (buffer.overflow || buffer.bytes.size() <= HEADER || buffer.bytes.size() > LIMIT - HASH) { return null; }
            out.write(digest().digest(buffer.bytes.toByteArray()));
            byte[] bytes = buffer.bytes.toByteArray();
            return new Write(bytes, new Head(this.baseId, this.baseHash, this.base, sid, digest().digest(bytes),
                    this.distance + 1, copy(changes)));
        }
    }
}
