/*******************************************************************************
 * Copyright (c) 2026 Contributors to the Eclipse Foundation
 * SPDX-License-Identifier: EPL-2.0
 ******************************************************************************/
package org.eclipse.kura.core.configuration;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.mock;

import java.util.List;
import java.util.Map;

import org.eclipse.kura.KuraErrorCode;
import org.eclipse.kura.KuraException;
import org.eclipse.kura.configuration.ComponentConfiguration;
import org.eclipse.kura.core.configuration.metatype.Tocd;
import org.junit.jupiter.api.Test;
import org.osgi.service.cm.ConfigurationAdmin;

/**
 * User decision of 2026-12-07: an update for a pid that nobody provides a definition for is an error,
 * not an accepted request that is silently ignored (R366).
 */
class UndefinedPidUpdateTest {

    private static class Fixture extends ConfigurationServiceImpl {
        @Override
        Tocd definitionForUpdate(String pid, Map<String, Object> properties) {
            if ("known.pid".equals(pid) || "factory.instance".equals(pid)
                    || "new.instance".equals(pid) && properties != null
                            && "known.factory".equals(properties.get(ConfigurationAdmin.SERVICE_FACTORYPID))) {
                return mock(Tocd.class);
            }
            return null;
        }

        @Override
        boolean servedByActivatedComponent(String pid) {
            return "live.without.definition".equals(pid);
        }
    }

    @Test
    void aPidWithoutDefinitionIsRefusedBeforeAnythingIsDispatched() {
        ConfigurationServiceImpl service = new Fixture();
        ComponentConfiguration ghost = new ComponentConfigurationImpl("ghost.pid", null, Map.of("value", 1));

        KuraException error = assertThrows(KuraException.class, () -> service.requireDefinitions(List.of(ghost)));
        assertEquals(KuraErrorCode.NOT_FOUND, error.getCode());

        // The public entry point refuses before it reaches the dispatcher, which an unactivated fixture has
        // no collaborators for: reaching it would fail differently.
        KuraException viaUpdate = assertThrows(KuraException.class,
                () -> service.updateConfiguration("ghost.pid", Map.of("value", 1), false));
        assertEquals(KuraErrorCode.NOT_FOUND, viaUpdate.getCode());

        ComponentConfiguration known = new ComponentConfigurationImpl("known.pid", null, Map.of("value", 1));
        KuraException batch = assertThrows(KuraException.class,
                () -> service.updateConfigurations(List.of(known, ghost), false));
        assertEquals(KuraErrorCode.NOT_FOUND, batch.getCode());
    }

    @Test
    void definedFactoryAndLiveTargetsAreAdmitted() {
        ConfigurationServiceImpl service = new Fixture();
        assertDoesNotThrow(() -> service.requireDefinitions(
                List.of(new ComponentConfigurationImpl("known.pid", null, Map.of("value", 1)))));
        assertDoesNotThrow(() -> service.requireDefinitions(List.of(new ComponentConfigurationImpl("new.instance", null,
                Map.of(ConfigurationAdmin.SERVICE_FACTORYPID, "known.factory")))));
        assertDoesNotThrow(() -> service.requireDefinitions(List.of(
                new ComponentConfigurationImpl("live.without.definition", null, Map.of("value", 1)))));
        assertDoesNotThrow(() -> service.requireDefinitions(List.of()));
    }
}
