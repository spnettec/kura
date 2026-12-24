/*
 * Copyright (c) 2026 YOFC IOT and others
 * SPDX-License-Identifier: EPL-2.0
 */
package org.eclipse.kura.core.token.jwt;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;

import java.nio.file.Files;
import java.nio.file.Path;

import org.junit.jupiter.api.Test;

import com.auth0.jwt.JWT;

class EmbeddedJwtTest {

    @Test
    void privateJarMatchesTheResolvedDependency() throws Exception {
        // Maven tests use the dependency directly. Equinox loads the unversioned copy instead.
        var embedded = EmbeddedJwtTest.class.getResource("/lib/java-jwt.jar");
        assertNotNull(embedded);
        Path dependency = Path.of(JWT.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        assertEquals(-1L, Files.mismatch(dependency, Path.of(embedded.toURI())));
    }
}
