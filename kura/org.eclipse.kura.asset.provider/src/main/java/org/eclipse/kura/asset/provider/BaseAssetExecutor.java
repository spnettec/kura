/*******************************************************************************
 * Copyright (c) 2018, 2020 Eurotech and/or its affiliates and others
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
package org.eclipse.kura.asset.provider;

import java.util.concurrent.Callable;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicReference;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

public class BaseAssetExecutor {

    private static final Logger logger = LoggerFactory.getLogger(BaseAssetExecutor.class);

    private final ExecutorService ioExecutor;
    private final boolean isIoExecutorShared;

    private final ExecutorService configExecutor;
    private final boolean isConfigExecutorShared;

    private final AtomicReference<CompletableFuture<Void>> queue = new AtomicReference<>(
            CompletableFuture.completedFuture(null));

    public BaseAssetExecutor(final ExecutorService ioExecutor, final ExecutorService configExecutor) {
        this(ioExecutor, false, configExecutor, false);
    }

    public BaseAssetExecutor(final ExecutorService ioExecutor, final boolean isIoExecutorShared,
            final ExecutorService configExecutor, final boolean isConfigExecutorShared) {
        this.ioExecutor = ioExecutor;
        this.isIoExecutorShared = isIoExecutorShared;
        this.configExecutor = configExecutor;
        this.isConfigExecutorShared = isConfigExecutorShared;
    }

    public <T> CompletableFuture<T> runIO(final Callable<T> task) {
        final CompletableFuture<T> result = new CompletableFuture<>();

        this.ioExecutor.execute(() -> {
            try {
                result.complete(task.call());
            } catch (Exception e) {
                result.completeExceptionally(e);
            }
        });

        return result;
    }

    public CompletableFuture<Void> runConfig(final Runnable task) {

        final CompletableFuture<Void> next = new CompletableFuture<>();
        // A null tail marks a closed executor. Already accepted cleanup work must
        // still be able to submit after an earlier configuration task completes.
        final CompletableFuture<Void> previous = this.queue.getAndUpdate(tail -> tail == null ? null : next);
        if (previous == null) {
            return CompletableFuture.failedFuture(new RejectedExecutionException("Asset configuration executor closed"));
        }

        previous.whenComplete((ok, err) -> {
            try {
                this.configExecutor.execute(() -> {
                    try {
                        task.run();
                        next.complete(null);
                    } catch (Exception e) {
                        logger.warn("Asset task failed", e);
                        next.completeExceptionally(e);
                    }
                });
            } catch (RejectedExecutionException e) {
                next.completeExceptionally(e);
            }
        });

        return next;
    }

    public void shutdown() {
        if (!this.isIoExecutorShared) {
            this.ioExecutor.shutdown();
        }
        if (!this.isConfigExecutorShared) {
            final CompletableFuture<Void> pending = this.queue.getAndSet(null);
            if (pending != null) {
                pending.whenComplete((ok, err) -> this.configExecutor.shutdown());
            }
        }
    }
}
