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

package org.eclipse.kura.internal.rest.provider;

import java.io.IOException;
import java.util.Set;

import org.eclipse.kura.internal.rest.auth.SessionRestService;
import org.eclipse.kura.internal.rest.auth.SessionRestServiceConstants;

import jakarta.annotation.Priority;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.ws.rs.Priorities;
import jakarta.ws.rs.container.ContainerRequestContext;
import jakarta.ws.rs.container.ContainerRequestFilter;
import jakarta.ws.rs.container.ResourceInfo;
import jakarta.ws.rs.core.Context;
import jakarta.ws.rs.core.Response;
import jakarta.ws.rs.ext.Provider;

@Provider
@Priority(Priorities.AUTHENTICATION - 100)
class IncomingPortCheckFilter implements ContainerRequestFilter {

    @Context
    private HttpServletRequest request;

    @Context
    private ResourceInfo resource;

    private volatile Set<Integer> allowedPorts = Set.of();

    public void setAllowedPorts(final Set<Integer> allowedPorts) {
        this.allowedPorts = Set.copyOf(allowedPorts);
    }

    @Override
    public void filter(final ContainerRequestContext requestContext) throws IOException {

        RestServiceUtils.initAuditContext(requestContext, request);

        final Set<Integer> ports = this.allowedPorts;
        final int port = this.request.getLocalPort();
        final boolean http = !this.request.isSecure();
        if (ports.contains(port)) {
            if (http) {
                this.request.setAttribute(SessionRestServiceConstants.HTTP_SESSION_PORT, port);
            }
        } else if (!ports.isEmpty() || (http && SessionRestService.class.isAssignableFrom(resource.getResourceClass()))) {
            // An empty list retains the old unrestricted REST behaviour except for cleartext sessions.
            // Use the matched resource, not a path prefix or a client-supplied Host/Forwarded port.
            requestContext.abortWith(Response.status(Response.Status.NOT_FOUND).build());
        }
    }

}
