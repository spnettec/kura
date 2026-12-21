/*******************************************************************************
 * Copyright (c) 2026 Contributors to the Eclipse Foundation
 * SPDX-License-Identifier: EPL-2.0
 ******************************************************************************/
package org.eclipse.kura.core.configuration.snapshot;

import java.util.List;
import java.util.Optional;

import org.eclipse.kura.KuraException;
import org.eclipse.kura.configuration.ComponentConfiguration;

/**
 * Optional single-snapshot projections. Registered by the configuration service
 * itself. The values are historical, detached and subject to the same access
 * checks as getSnapshot. This service does not change recovery or rollback.
 */
public interface SnapshotQuery {

    List<String> getSnapshotPids(long snapshotId) throws KuraException;

    Optional<ComponentConfiguration> getSnapshotComponent(long snapshotId, String pid) throws KuraException;
}
