/*******************************************************************************
 * Copyright (c) 2026 Contributors to the Eclipse Foundation
 * SPDX-License-Identifier: EPL-2.0
 ******************************************************************************/
package org.eclipse.kura.core.configuration;

import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.HashMap;
import java.util.List;
import java.util.Map;

import org.eclipse.kura.KuraErrorCode;
import org.eclipse.kura.KuraException;
import org.eclipse.kura.configuration.ComponentConfiguration;
import org.junit.jupiter.api.Test;

/**
 * R337: the writer of a self-configuring component waits, outside the service lock, until the component
 * reports the submitted values (Config Admin delivers updated() asynchronously).
 */
class SelfConfiguringUptakeWaitTest {

    private static class Fixture extends ConfigurationServiceImpl {
        final Map<String, Object> view = new HashMap<>(Map.of("port", 22));
        int reads;
        boolean never;

        @Override
        boolean servedByActivatedComponent(String pid) {
            return "self.pid".equals(pid);
        }

        @Override
        ComponentConfiguration selfView(String pid) throws KuraException {
            reads++;
            if (!never && reads >= 3) {
                view.put("port", 8080);
            }
            return new ComponentConfigurationImpl(pid, null, new HashMap<>(view));
        }
    }

    @Test
    void theWriterWaitsUntilTheComponentReportsTheSubmittedValues() {
        Fixture service = new Fixture();
        Map<String, Object> merged = Map.of("port", 8080);
        long start = System.nanoTime();
        service.awaitUptake("self.pid", merged, Map.of("port", 8080));
        long elapsedMs = (System.nanoTime() - start) / 1_000_000;
        assertTrue(elapsedMs >= 40, "the wait ended before the component had the value: " + elapsedMs);
        assertTrue(elapsedMs < 1500, "the wait went on after the component had the value: " + elapsedMs);
        assertTrue(service.reads >= 3);
    }

    @Test
    void anAlreadyCurrentViewAnUnservedPidOrAnUnknownKeyEndsWithoutWaiting() {
        Fixture service = new Fixture();
        service.view.put("port", 8080);
        long start = System.nanoTime();
        service.awaitUptake("self.pid", Map.of("port", 8080), Map.of("port", 8080));
        assertTrue((System.nanoTime() - start) / 1_000_000 < 40);
        service.awaitUptake("other.pid", Map.of("port", 8080), Map.of("port", 8080));
        service.awaitUptake("self.pid", null, Map.of("port", 8080));
        service.awaitUptake("self.pid", Map.of("port", 8080), null);
        assertTrue(service.reads == 1, "only the served pid is read");
    }

    @Test
    void aViewThatNeverArrivesEndsTheWriteAfterTwoSecondsWithoutFailingIt() {
        Fixture service = new Fixture();
        service.never = true;
        long start = System.nanoTime();
        service.awaitUptake("self.pid", Map.of("port", 8080), Map.of("port", 8080));
        long elapsedMs = (System.nanoTime() - start) / 1_000_000;
        assertTrue(elapsedMs >= 1900 && elapsedMs < 3500, "bounded wait: " + elapsedMs);
    }

    @Test
    void aBulkImportHasOneWaitBudgetForAllMissingUpdates() {
        var service = new Fixture();
        service.never = true;
        Map<String,Object> expected = Map.of("port", 8080);
        var item = new ComponentConfigurationImpl("self.pid", null, expected);
        long start = System.nanoTime();
        service.awaitApplied(java.util.Collections.nCopies(3, item), Map.of("self.pid", expected));
        long elapsed = (System.nanoTime() - start) / 1_000_000;
        assertTrue(elapsed >= 1900 && elapsed < 3500, "batch wait " + elapsed);
    }

    @Test
    void bothPublicAuditEntrypointsReleaseTheMonitorBeforeWaiting() throws Exception {
        class Audited extends ConfigurationServiceAuditFacade {
            int completions;
            @Override public java.util.Set<Long> getSnapshots() { return java.util.Set.of(); }
            @Override void requireDefinitions(List<ComponentConfiguration> updates) {
                assertTrue(Thread.holdsLock(this));
            }
            @Override public List<ComponentConfiguration> getComponentConfigurations() { return List.of(); }
            @Override void awaitApplied(List<ComponentConfiguration> applied, Map<String, Map<String, Object>> changes) {
                assertTrue(!Thread.holdsLock(this), "callbacks must be able to re-enter");
                completions++;
            }
        }
        var audited = new Audited();
        audited.updateConfigurations(List.of());
        audited.updateConfigurations(List.of(), false);
        assertTrue(audited.completions == 2);
    }

    @Test
    void anUnreadableViewIsNotAnError() {
        class Unreadable extends Fixture {
            @Override
            ComponentConfiguration selfView(String pid) throws KuraException {
                throw new KuraException(KuraErrorCode.CONFIGURATION_ERROR);
            }
        }
        long start = System.nanoTime();
        new Unreadable().awaitUptake("self.pid", Map.of("port", 8080), Map.of("port", 8080));
        assertTrue((System.nanoTime() - start) / 1_000_000 < 1000);
    }
}
