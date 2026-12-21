/*
 * SPDX-License-Identifier: EPL-2.0
 */
package org.eclipse.equinox.internal.cm;

import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import org.osgi.framework.Filter;
import org.osgi.service.cm.ConfigurationAdmin;

/** Narrow SCR's exact singleton and targeted factory lookups before copying configuration dictionaries. */
final class PidCandidates {

    private static final Pattern EQUALITY = Pattern.compile(
            "\\((service\\.pid|service\\.factoryPid)=([^()\\\\*\\s]++)\\)");

    private PidCandidates() {
    }

    static void retain(List<ConfigurationImpl> snapshot, Filter filter) {
        // FrameworkUtil has already parsed the filter. Only accept one literal equality or a flat OR
        // on one immutable identity. Escapes, substrings, other attributes and nested expressions fall through.
        String expression = filter.toString();
        boolean or = expression.startsWith("(|");
        int start = or ? 2 : 0;
        int end = expression.length() - (or ? 1 : 0);
        Matcher term = EQUALITY.matcher(expression);
        String key = null;
        Set<String> values = new HashSet<>();
        while (start < end) {
            if (!term.region(start, end).lookingAt() || (key != null && !key.equals(term.group(1)))) {
                return;
            }
            key = term.group(1);
            values.add(term.group(2));
            start = term.end();
            if (!or && start != end) {
                return;
            }
        }
        if (!values.isEmpty()) {
            // Never take a configuration lock under the store lock. Use getters tolerant of concurrent deletion.
            // Equinox still checks live properties, full filter, deletion and access for every remaining entry.
            boolean factory = ConfigurationAdmin.SERVICE_FACTORYPID.equals(key);
            snapshot.removeIf(c -> !values.contains(factory ? c.getFactoryPid(false) : c.getPid(false)));
        }
    }
}
