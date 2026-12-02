/*******************************************************************************
 * Copyright (c) 2018, 2020 Red Hat Inc and others
 * 
 * This program and the accompanying materials are made
 * available under the terms of the Eclipse Public License 2.0
 * which is available at https://www.eclipse.org/legal/epl-2.0/
 * 
 * SPDX-License-Identifier: EPL-2.0
 * 
 * Contributors:
 *  Red Hat Inc 
 *  Eurotech
 *******************************************************************************/
package org.eclipse.kura.util.osgi;

import java.util.Collections;
import java.util.HashMap;
import java.util.Map;
import java.util.Objects;
import java.util.function.Consumer;

import org.osgi.framework.BundleContext;
import org.osgi.framework.Filter;
import org.osgi.framework.ServiceReference;
import org.osgi.util.tracker.ServiceTracker;
import org.osgi.util.tracker.ServiceTrackerCustomizer;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Track the highest ranking service instance.
 *
 * @param <T>
 *                The service type to track
 */
public class SingleServiceTracker<T> {

    private static final Logger logger = LoggerFactory.getLogger(SingleServiceTracker.class);

    private final ServiceTrackerCustomizer<T, T> customizer = new ServiceTrackerCustomizer<T, T>() {

        @Override
        public T addingService(final ServiceReference<T> reference) {
            return adding(reference);
        }

        @Override
        public void modifiedService(final ServiceReference<T> reference, T service) {
            modified(reference, service);
        }

        @Override
        public void removedService(final ServiceReference<T> reference, T service) {
            removed(reference, service);
        }
    };

    private final BundleContext context;
    private final Consumer<T> consumer;
    private final ServiceTracker<T, T> tracker;

    private final Map<ServiceReference<T>, T> services = new HashMap<>();
    private volatile T currentService;
    private boolean notifying;

    public SingleServiceTracker(final BundleContext context, final Class<T> clazz, final Consumer<T> consumer) {
        Objects.requireNonNull(context);
        Objects.requireNonNull(clazz);
        Objects.requireNonNull(consumer);

        this.context = context;
        this.consumer = consumer;
        this.tracker = new ServiceTracker<>(context, clazz, this.customizer);
    }

    public SingleServiceTracker(final BundleContext context, final Filter filter, final Consumer<T> consumer) {
        Objects.requireNonNull(context);
        Objects.requireNonNull(filter);
        Objects.requireNonNull(consumer);

        this.context = context;
        this.consumer = consumer;
        this.tracker = new ServiceTracker<>(context, filter, this.customizer);
    }

    public void open() {
        this.tracker.open();
    }

    public void close() {
        this.tracker.close();
    }

    protected T adding(final ServiceReference<T> reference) {
        final T service = this.context.getService(reference);
        if (service != null) {
            updateSelection(() -> this.services.put(reference, service));
        }
        return service;
    }

    protected void modified(final ServiceReference<T> reference, final T service) {
        updateSelection(() -> this.services.replace(reference, service));
    }

    protected void removed(final ServiceReference<T> reference, final T service) {
        try {
            updateSelection(() -> this.services.remove(reference));
        } finally {
            this.context.ungetService(reference);
        }
    }

    private void updateSelection(final Runnable update) {
        T selected;
        synchronized (this.services) {
            update.run();
            // ServiceReference orders by ranking and then by the oldest service ID.
            selected = this.services.isEmpty() ? null : this.services.get(Collections.max(this.services.keySet()));
            if (selected == this.currentService) {
                return;
            }
            this.currentService = selected;
            if (this.notifying) {
                return;
            }
            this.notifying = true;
        }
        // Serialize notifications while allowing concurrent and reentrant registry events.
        while (true) {
            notifyService(selected);
            synchronized (this.services) {
                if (selected == this.currentService) {
                    this.notifying = false;
                    return;
                }
                selected = this.currentService;
            }
        }
    }

    protected void notifyService(final T service) {

        try {
            this.consumer.accept(service);
        } catch (final Exception e) {
            logger.warn("Failed to notify changed service", e);
        }

    }

    public T getService() {

        return this.currentService;

    }

}
