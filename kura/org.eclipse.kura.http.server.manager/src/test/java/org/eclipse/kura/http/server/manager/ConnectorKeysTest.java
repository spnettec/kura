/*******************************************************************************
 * Copyright (c) 2026 Contributors to the Eclipse Foundation
 * SPDX-License-Identifier: EPL-2.0
 ******************************************************************************/
package org.eclipse.kura.http.server.manager;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import java.security.KeyStore;
import java.util.List;
import java.util.Set;
import javax.net.ssl.KeyManager;

import org.eclipse.kura.http.server.manager.BaseSslContextFactory.StartupKeys;
import org.eclipse.kura.security.keystore.KeystoreService;
import org.junit.jupiter.api.Test;

class ConnectorKeysTest {
    @Test
    void onlySameStartStoreAndAlgorithmShareSuccessfulReads() throws Exception {
        var service = mock(KeystoreService.class);
        var first = mock(KeyManager.class);
        var second = mock(KeyManager.class);
        var store = KeyStore.getInstance("PKCS12");
        var rotated = KeyStore.getInstance("PKCS12");
        when(service.getKeyStore()).thenReturn(store, rotated);
        when(service.getKeyManagers("server")).thenReturn(List.of(first)).thenReturn(List.of(second));
        when(service.getKeyManagers("other")).thenReturn(List.of(second));
        var https = new BaseSslContextFactory(service);
        var mtls = new ClientAuthSslContextFactoryImpl(service, true, Set.of());
        https.setKeyManagerFactoryAlgorithm("server");
        mtls.setKeyManagerFactoryAlgorithm("server");
        try (var keys = new StartupKeys(service)) {
            https.configureStores(keys);
            mtls.configureStores(keys);
            assertSame(store, https.getKeyStore());
            assertSame(store, mtls.getTrustStore());
            assertNotSame(https, mtls);
            assertTrue(mtls.isValidatePeerCerts());
            assertFalse(https.isValidatePeerCerts());
            assertSame(first, https.getKeyManagers(store)[0]);
            https.getKeyManagers(store)[0] = null;
            assertSame(first, mtls.getKeyManagers(store)[0]);
            verify(service).getKeyStore();
            verify(service).getKeyManagers("server");
            assertSame(second, keys.managers(store, "other")[0]);
            assertSame(second, keys.managers(rotated, "server")[0]);
        }
        assertSame(second, https.getKeyManagers(store)[0]);
        verify(service, times(3)).getKeyManagers("server");
        try (var next = new StartupKeys(service)) {
            assertSame(rotated, next.store());
        }
    }

    @Test
    void failedLoadDoesNotPoisonTheNextConnector() throws Exception {
        var service = mock(KeystoreService.class);
        var store = KeyStore.getInstance("PKCS12");
        when(service.getKeyStore()).thenThrow(new IllegalStateException()).thenReturn(store);
        var key = mock(KeyManager.class);
        when(service.getKeyManagers("server")).thenThrow(new IllegalStateException()).thenReturn(List.of(key));
        try (var keys = new StartupKeys(service)) {
            assertThrows(IllegalStateException.class, keys::store);
            assertSame(store, keys.store());
            assertThrows(IllegalStateException.class, () -> keys.managers(store, "server"));
            assertSame(key, keys.managers(store, "server")[0]);
        }
    }
}
