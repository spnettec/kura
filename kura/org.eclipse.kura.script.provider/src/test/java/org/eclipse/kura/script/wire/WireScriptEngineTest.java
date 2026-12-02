/*******************************************************************************
 * Copyright (c) 2022 Eurotech and/or its affiliates and others
 *
 * This program and the accompanying materials are made
 * available under the terms of the Eclipse Public License 2.0
 * which is available at https://www.eclipse.org/legal/epl-2.0/
 *
 * SPDX-License-Identifier: EPL-2.0
 *
 * Contributors:
 *  Eurotech
 ******************************************************************************/
package org.eclipse.kura.script.wire;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

class WireScriptEngineTest {

    private final WireScriptEngine engine = new WireScriptEngine() {};

    @AfterEach
    void closeEngine() {
        this.engine.closeEngine();
    }

    @Test
    void engineStartsUninitialized() {
        assertFalse(this.engine.isEngineInit());
    }

    @Test
    void initCreatesAnEngine() {
        this.engine.initEngine();
        assertTrue(this.engine.isEngineInit());
    }

    @Test
    void closeClearsTheEngine() {
        this.engine.initEngine();
        assertTrue(this.engine.isEngineInit());
        this.engine.closeEngine();
        assertFalse(this.engine.isEngineInit());
    }

    @Test
    void quitIsUnavailable() {
        assertGlobalIsUndefined("quit");
    }

    @Test
    void exitIsUnavailable() {
        assertGlobalIsUndefined("exit");
    }

    private void assertGlobalIsUndefined(String name) {
        this.engine.initEngine();
        this.engine.evaluate("typeof " + name + " === 'undefined'");
        assertTrue(this.engine.getResultAsBoolean().orElseThrow().getValue());
    }
}
