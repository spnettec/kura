/*******************************************************************************
 * Copyright (c) 2025 Eurotech and/or its affiliates and others
 *
 * This program and the accompanying materials are made
 * available under the terms of the Eclipse Public License 2.0
 * which is available at https://www.eclipse.org/legal/epl-2.0/
 *
 * SPDX-License-Identifier: EPL-2.0
 *
 * Contributors:
 *  Eurotech
 *******************************************************************************/

package org.eclipse.kura.http.server.manager;

import java.security.KeyStore;
import java.util.HashMap;
import java.util.Map;

import javax.net.ssl.KeyManager;

import org.eclipse.jetty.util.ssl.SslContextFactory;
import org.eclipse.kura.KuraException;
import org.eclipse.kura.security.keystore.KeystoreService;

public class BaseSslContextFactory extends SslContextFactory.Server {

    protected final KeystoreService keystoreService;
    private StartupKeys startup;

    // Confined to one Jetty start. Keep trust, revocation policy and SSLContext per connector.
    // A later Jetty reload or a replacement server must always consult the live service again.
    static final class StartupKeys implements AutoCloseable {
        private final KeystoreService service;
        private final Map<String, KeyManager[]> managers = new HashMap<>();
        private KeyStore store;
        private boolean closed;

        StartupKeys(KeystoreService service) {
            this.service = service;
        }

        synchronized KeyStore store() throws KuraException {
            if (this.closed) { return this.service.getKeyStore(); }
            if (this.store == null) { this.store = this.service.getKeyStore(); }
            return this.store;
        }

        synchronized KeyManager[] managers(KeyStore current, String algorithm) throws KuraException {
            if (this.closed || current != this.store || current == null) {
                return this.service.getKeyManagers(algorithm).toArray(KeyManager[]::new);
            }
            KeyManager[] keys = this.managers.get(algorithm);
            if (keys == null) {
                keys = this.service.getKeyManagers(algorithm).toArray(KeyManager[]::new);
                this.managers.put(algorithm, keys);
            }
            return keys.clone();
        }

        @Override
        public synchronized void close() {
            this.closed = true;
            this.store = null;
            this.managers.clear();
        }
    }

    void configureStores(StartupKeys keys) throws KuraException {
        KeyStore store = keys.store();
        setKeyStore(store);
        setTrustStore(store);
        this.startup = keys;
    }

    public BaseSslContextFactory(final KeystoreService keystoreService) {
        this.keystoreService = keystoreService;
    }

    @Override
    protected KeyManager[] getKeyManagers(KeyStore keyStore) throws Exception {
        String algorithm = getKeyManagerFactoryAlgorithm();
        return this.startup == null ? this.keystoreService.getKeyManagers(algorithm).toArray(KeyManager[]::new)
                : this.startup.managers(keyStore, algorithm);
    }

}
