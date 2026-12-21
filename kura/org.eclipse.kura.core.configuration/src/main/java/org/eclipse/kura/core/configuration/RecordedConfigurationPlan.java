/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.core.configuration;

import org.eclipse.kura.configuration.*;
import org.eclipse.kura.configuration.ConfigurationRevisionService.*;

import java.util.*;

/** Detached input; receipt metadata deliberately contains no property values or tokens. */
final class RecordedConfigurationPlan {
    final List<ComponentConfiguration> updates;
    final List<Creation> creations;
    final Set<String> deletions;
    final Map<String, String> guards;
    final DeletionGuard deletionGuard;
    final Map<String, String> createdFactories;
    final Set<String> updatedPids;
    final Set<String> scope;
    static final int IMPORT_LIMIT = 4096;
    final ImportOptions importing;

    // Only a snapshot import can change more than 512 PIDs or supply an
    // entire large component. The same site profile as readRevision applies.
    record ImportOptions(long latest, Map<String, Set<String>> removals,
            java.util.function.Function<String, ConfigurationRevision.Budget> budget) {}

    private ConfigurationRevision.Budget budget(String pid) {
        return importing == null ? ConfigurationRevision.Budget.DEFAULT : importing.budget().apply(pid);
    }

    RecordedConfigurationPlan(
            List<ComponentConfiguration> updates,
            List<Creation> creations,
            Set<String> deletions,
            Map<String, String> guards,
            DeletionGuard deletionGuard)
            throws Rejected {
        this(updates, creations, deletions, guards, deletionGuard, null);
    }

    RecordedConfigurationPlan(List<ComponentConfiguration> updates, List<Creation> creations,
            Set<String> deletions, Map<String, String> guards, DeletionGuard deletionGuard, ImportOptions importing)
            throws Rejected {
        this.importing = importing;
        int limit = importing == null ? 512 : IMPORT_LIMIT;
        if (updates == null
                || creations == null
                || deletions == null
                || guards == null
                || updates.size() + creations.size() + deletions.size() == 0
                || updates.size() + creations.size() + deletions.size() > limit
                || guards.size() > limit) throw invalid();
        this.updates = new ArrayList<>();
        this.creations = new ArrayList<>();
        this.deletions = new HashSet<>(deletions);
        this.guards = new HashMap<>(guards);
        this.updatedPids = new HashSet<>();
        this.createdFactories = new HashMap<>();
        this.scope = new HashSet<>();
        long fields = 0;
        for (ComponentConfiguration value : new ArrayList<>(updates)) {
            if (value == null) throw invalid();
            String pid = pid(value.getPid());
            if (!updatedPids.add(pid) || value.getConfigurationProperties() == null) throw invalid();
            fields += value.getConfigurationProperties().size();
            if (importing != null && fields > 500_000) throw invalid();
            this.updates.add(
                    new ComponentConfigurationImpl(
                            pid,
                            null,
                            ConfigurationRevision.copyEditProperties(
                                    value.getConfigurationProperties(), budget(pid))));
        }
        for (Creation value : new ArrayList<>(creations)) {
            if (value == null) throw invalid();
            String pid = pid(value.pid()), factory = pid(value.factoryPid());
            if (createdFactories.put(pid, factory) != null || value.properties() == null) throw invalid();
            fields += value.properties().size();
            if (importing != null && fields > 500_000) throw invalid();
            this.creations.add(
                    new Creation(
                            factory,
                            pid,
                            ConfigurationRevision.copyEditProperties(value.properties(), budget(factory))));
        }
        for (String value : this.deletions) pid(value);
        for (var entry : this.guards.entrySet()) {
            pid(entry.getKey());
            if (entry.getValue() == null || !entry.getValue().matches("[0-9a-f]{64}"))
                throw invalid();
        }
        this.scope.addAll(this.guards.keySet());
        this.scope.addAll(this.updatedPids);
        this.scope.addAll(this.deletions);
        this.scope.addAll(this.createdFactories.keySet());
        if (this.scope.size() > (importing == null ? 1024 : IMPORT_LIMIT)) throw invalid();
        if (importing != null && (!this.deletions.isEmpty() || importing.latest() < 0
                || !this.updatedPids.containsAll(importing.removals().keySet()))) throw invalid();
        if (deletionGuard == null) this.deletionGuard = null;
        else {
            var factories = deletionGuard.factoryPids();
            var references = deletionGuard.pidReferenceProperties();
            if (factories == null || references == null) throw invalid();
            this.deletionGuard = new DeletionGuard(factories, references);
        }
    }

    static String pid(String value) throws Rejected {
        if (value == null
                || value.isBlank()
                || value.getBytes(java.nio.charset.StandardCharsets.UTF_8).length > 512
                || value.codePoints().anyMatch(Character::isISOControl)) throw invalid();
        return value;
    }

    private static Rejected invalid() {
        return new Rejected(Reason.INVALID_ARGUMENT);
    }
}
