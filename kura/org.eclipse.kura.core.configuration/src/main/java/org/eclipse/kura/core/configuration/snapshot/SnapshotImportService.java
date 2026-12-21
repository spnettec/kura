/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.core.configuration.snapshot;

import java.util.List;
import java.util.Map;
import java.util.Set;

import org.eclipse.kura.KuraException;
import org.eclipse.kura.configuration.ComponentConfiguration;
import org.eclipse.kura.configuration.ConfigurationRevisionService.Creation;

/**
 * Optional, single-dispatch import of a reviewed set of snapshot fields. The
 * caller must authorize the file and validate its schema and references. No
 * implicit deletion of instances. An absent property is preserved unless it
 * is explicitly removed from a self-configuring component. The operation ID
 * uses ConfigurationOperationReceiptService and must never be replayed.
 */
public interface SnapshotImportService {
    void applySnapshotImportIfUnchanged(String operationId, long expectedLatest,
            List<ComponentConfiguration> updates, List<Creation> creations, Map<String, String> revisions,
            Map<String, Set<String>> removals) throws KuraException;
}
