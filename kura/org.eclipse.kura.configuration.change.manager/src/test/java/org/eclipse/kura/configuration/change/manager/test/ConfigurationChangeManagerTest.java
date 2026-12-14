/*******************************************************************************
 * Copyright (c) 2022, 2026 Eurotech and/or its affiliates and others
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

package org.eclipse.kura.configuration.change.manager.test;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

import org.eclipse.kura.configuration.change.manager.ComponentsServiceTracker;
import org.eclipse.kura.configuration.change.manager.ConfigurationChangeManager;
import org.eclipse.kura.configuration.change.manager.ConfigurationChangeManagerOptions;
import org.eclipse.kura.configuration.change.manager.test.mocks.MockCloudPublisher;
import org.eclipse.kura.configuration.change.manager.test.mocks.MockServiceTracker;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import static org.mockito.Mockito.mock;

public class ConfigurationChangeManagerTest {

    private MockCloudPublisher mockPublisher = new MockCloudPublisher();
    private MockServiceTracker mockServiceTracker = new MockServiceTracker();
    private ConfigurationChangeManager configurationChangeManager = new ConfigurationChangeManager();

    /*
     * Scenarios
     */

    @Test
    public void shouldNotPublishWhenDisabled() throws InterruptedException, ExecutionException {
        givenConfigurationChangeManager(false, 0L);

        whenConfigurationChanges("test.pid");

        thenNoMessagesPublished(0L);
    }

    @Test
    public void shouldPublishOneMessage() throws InterruptedException, ExecutionException, TimeoutException {
        givenConfigurationChangeManager(true, 2L);

        whenConfigurationChanges("test1", "test2");

        thenMessagePublished(2L, "test1", "test2");
    }

    @Test
    public void shouldAccumulateAndPublishOneMessages() throws InterruptedException, ExecutionException {
        givenConfigurationChangeManager(true, 10L);

        whenConfigurationChanges("pid1", "pid2", "pid3", "pid4", "pid5", "pid5");

        thenMessagePublished(10L, "pid1", "pid2", "pid3", "pid4", "pid5");
    }

    @Test
    void deactivationCancelsPendingWorkAndStopsAcceptingChanges() throws Exception {
        givenConfigurationChangeManager(true, 60L);
        whenConfigurationChanges("queued.pid");

        this.configurationChangeManager.deactivate();
        whenConfigurationChanges("late.pid");

        var field = ConfigurationChangeManager.class.getDeclaredField("scheduledSendQueueExecutor");
        field.setAccessible(true);
        var executor = (java.util.concurrent.ScheduledExecutorService) field.get(this.configurationChangeManager);
        assertTrue(executor.isTerminated());
        assertFalse(this.mockPublisher.isPidPublished("queued.pid"));
        assertFalse(this.mockPublisher.isPidPublished("late.pid"));
    }

    /*
     * Steps
     */

    /*
     * Given
     */

    private void givenConfigurationChangeManager(boolean enabled, long sendDelaySec) {
        Map<String, Object> properties = new HashMap<>();
        properties.put(ConfigurationChangeManagerOptions.KEY_ENABLED, enabled);
        properties.put(ConfigurationChangeManagerOptions.KEY_SEND_DELAY, sendDelaySec);

        this.configurationChangeManager.updated(properties);
    }

    /*
     * When
     */

    private void whenConfigurationChanges(String... changedPids) {
        for (String pid : changedPids) {
            this.mockServiceTracker.simulateConfigChange(pid);
        }
    }

    /*
     * Then
     */

    private void thenNoMessagesPublished(long sendDelaySec)
            throws InterruptedException, ExecutionException {
        CountDownLatch waitForSendDelay = new CountDownLatch(1);
        this.mockPublisher.addPublishCountLatch(waitForSendDelay);
        assertFalse(waitForSendDelay.await(sendDelaySec + 5, TimeUnit.SECONDS));
    }

    private void thenMessagePublished(long sendDelaySec, String... changedPids)
            throws InterruptedException, ExecutionException {
        CountDownLatch waitForSendDelay = new CountDownLatch(1);
        this.mockPublisher.addPublishCountLatch(waitForSendDelay);
        waitForSendDelay.await(sendDelaySec + 5, TimeUnit.SECONDS);

        for (String pid : changedPids) {
            assertTrue(this.mockPublisher.isPidPublished(pid), "Not all pids have been published.");
        }
    }

    /*
     * Utilities
     */

    @BeforeEach
    public void setUp() throws ReflectiveOperationException {
        var field = ConfigurationChangeManager.class.getDeclaredField("serviceTracker");
        field.setAccessible(true);
        field.set(this.configurationChangeManager, mock(ComponentsServiceTracker.class));
        this.configurationChangeManager.setCloudPublisher(this.mockPublisher);
        this.mockServiceTracker.setServiceTrackerListener(this.configurationChangeManager);
    }

    @AfterEach
    void stopManager() {
        this.configurationChangeManager.deactivate();
    }
}
