/*******************************************************************************
 * Copyright (c) 2016, 2024 Eurotech and/or its affiliates and others
 *
 * This program and the accompanying materials are made
 * available under the terms of the Eclipse Public License 2.0
 * which is available at https://www.eclipse.org/legal/epl-2.0/
 *
 * SPDX-License-Identifier: EPL-2.0
 *
 * Contributors:
 *  Eurotech
 *  Amit Kumar Mondal
 *  Red Hat Inc
 *
 *******************************************************************************/
package org.eclipse.kura.asset.provider;

import static java.util.Objects.isNull;
import static java.util.Objects.requireNonNull;
import static org.eclipse.kura.channel.ChannelFlag.FAILURE;
import static org.eclipse.kura.channel.ChannelType.READ;
import static org.eclipse.kura.channel.ChannelType.READ_WRITE;
import static org.eclipse.kura.channel.ChannelType.WRITE;

import java.util.ArrayList;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Hashtable;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

import org.eclipse.kura.KuraErrorCode;
import org.eclipse.kura.KuraException;
import org.eclipse.kura.annotation.Extensible;
import org.eclipse.kura.asset.Asset;
import org.eclipse.kura.asset.AssetConfiguration;
import org.eclipse.kura.channel.Channel;
import org.eclipse.kura.channel.ChannelRecord;
import org.eclipse.kura.channel.ChannelStatus;
import org.eclipse.kura.channel.ChannelType;
import org.eclipse.kura.channel.ScaleOffsetType;
import org.eclipse.kura.channel.listener.ChannelEvent;
import org.eclipse.kura.channel.listener.ChannelListener;
import org.eclipse.kura.configuration.ComponentConfiguration;
import org.eclipse.kura.configuration.ConfigurationService;
import org.eclipse.kura.configuration.Password;
import org.eclipse.kura.configuration.SelfConfiguringComponent;
import org.eclipse.kura.configuration.metatype.AD;
import org.eclipse.kura.configuration.metatype.Scalar;
import org.eclipse.kura.core.configuration.ComponentConfigurationImpl;
import org.eclipse.kura.core.configuration.metatype.Tad;
import org.eclipse.kura.core.configuration.metatype.Tocd;
import org.eclipse.kura.core.configuration.util.CollectionsUtil;
import org.eclipse.kura.driver.Driver;
import org.eclipse.kura.driver.PreparedRead;
import org.eclipse.kura.internal.asset.provider.BaseAssetConfiguration;
import org.eclipse.kura.internal.asset.provider.helper.ChannelRecordHelper;
import org.eclipse.kura.type.DataType;
import org.eclipse.kura.type.TypedValue;
import org.eclipse.kura.type.TypedValues;
import org.eclipse.kura.util.osgi.FilterUtil;
import org.eclipse.kura.util.osgi.SingleServiceTracker;
import org.osgi.framework.BundleContext;
import org.osgi.framework.Filter;
import org.osgi.framework.FrameworkUtil;
import org.osgi.framework.InvalidSyntaxException;
import org.osgi.service.component.ComponentContext;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * The Class BaseAsset is basic implementation of {@code Asset}.
 *
 * BaseAsset persists the AssetConfguration using the
 * {@code ConfigurationService}.
 *
 * The configuration properites must conform to the following
 * specifications.<br>
 * <br>
 *
 * <ul>
 * <li>The value associated with <b><i>driver.pid</i></b> key in the map denotes
 * the driver instance PID (kura.service.pid) to be consumed by this asset</li>
 * <li>A value associated with <b><i>asset.desc</i></b> key denotes the asset
 * description</li>
 * <li>[name#property]</li> where name is a string denoting the channel's unique
 * name and the {@code [property]} denotes the protocol specific properties.
 * The name of a channel must be unique in the channels configurations of an
 * Asset, and is not
 * allowed to contain spaces or any of the following characters: <b>#</b>,
 * <b>_</b>.
 * </ul>
 *
 * The configuration properties of a channel belong to one of this two groups:
 * generic channel properties and
 * driver specific properties.
 * <br>
 * Generic channel properties begin with the '+' character, and are driver
 * independent.
 * The following generic channel properties must always be present in the
 * channel configuration:
 * <ul>
 * <li>{@code +type} identifies the channel type (READ, WRITE or READ_WRITE) as
 * specified by {@code ChannelType}</li>
 * <li>{@code +value.type} identifies the {@link org.eclipse.kura.type.DataType}
 * of the channel.</li>
 * </ul>
 * For example, the property keys above for a channel named channel1 would be
 * encoded as channel1#+type and
 * channel1#+value.type<br>
 *
 * The values of the <b>+value.type</b> and <b>+type</b> properties must me
 * mappable
 * respectively to a {@link org.eclipse.kura.type.DataType} and
 * {@code ChannelType} instance.
 * <br>
 * The value of these property can be either an instance of the corresponding
 * type,
 * or a string representation that equals the value returned by calling the
 * {@code toString()} method
 * on one of the enum variants of that type.
 *
 * <br>
 * Driver specific properties are defined by the driver, their keys cannot begin
 * with a '+' character.
 * For example, valid driver specific properties can be
 * channel1#modbus.register,
 * channel1#modbus.unit.id etc.<br>
 * <br>
 *
 * @see AssetOptions
 * @see AssetConfiguration
 */
@Extensible
public class BaseAsset implements Asset, SelfConfiguringComponent {

    /** Configuration PID Property. */
    public static final String CONF_PID = "org.eclipse.kura.asset";

    private static final Logger logger = LoggerFactory.getLogger(BaseAsset.class);

    // DS registration metadata is not part of an Asset's portable configuration.
    private static final Set<String> REGISTRATION_PROPERTIES = Set.of("component.id", "component.name",
            "service.id", "service.bundleid", "service.scope", "service.bundleLocation", "objectClass",
            "osgi.ds.satisfying.condition.target", "kura.ui.service.hide", "kura.ui.toolsSorted");

    /** Container of channel listeners registered by this Asset. */
    protected final Set<ChannelListenerHolder> channelListeners = new HashSet<>();

    private BaseAssetConfiguration config;

    private ComponentContext context;

    private SingleServiceTracker<Driver> driverServiceTracker;

    private static final ThreadFactory IO_THREADS = Thread.ofVirtual().name("kura-asset-io-", 0).factory();
    private static final ThreadFactory CONFIG_THREADS = Thread.ofVirtual().name("kura-asset-config-", 0).factory();

    private BaseAssetExecutor executor;

    private final AtomicReference<DriverState> driverState = new AtomicReference<>();

    /**
     * OSGi service component callback while activation.
     *
     * @param componentContext
     *            the component context
     * @param properties
     *            the service properties
     */
    protected void activate(final ComponentContext componentContext, final Map<String, Object> properties) {
        logger.debug("activating...");
        this.context = componentContext;
        this.executor = initBaseAssetExecutor();
        updated(properties);
        logger.debug("activating...done");
    }

    /**
     * OSGi service component update callback.
     *
     * @param properties
     *            the service properties
     */
    public void updated(final Map<String, Object> properties) {

        logger.debug("loading asset configuration...");
        final long start = logger.isDebugEnabled() ? System.nanoTime() : 0L;
        try {
            this.config = new BaseAssetConfiguration(getOCD(), this.context, properties);
        } catch (final Exception e) {
            logger.warn("Failed to retrieve properties from config", e);
        }
        if (start != 0L) {
            logger.debug("loading asset configuration...done in {} ms", (System.nanoTime() - start) / 1_000_000L);
        }

        reopenDriverTracker(this.config.getAssetConfiguration().getDriverPid());
    }

    /**
     * OSGi service component callback while deactivation.
     *
     * @param context
     *            the component context
     */
    protected void deactivate(final ComponentContext context) {
        logger.debug("deactivating...");

        if (this.driverServiceTracker != null) {
            this.driverServiceTracker.close();
        }

        this.executor.shutdown();

        logger.debug("deactivating...done");
    }

    /**
     * Tracks the Driver in the OSGi service registry with the specified driver
     * PID.
     *
     * @param driverId
     *            the identifier of the driver
     * @throws NullPointerException
     *             if driver id provided is null
     */
    private void reopenDriverTracker(final String driverId) {
        requireNonNull(driverId, "Driver PID cannot be null");
        logger.debug("Attaching driver instance...");

        if (this.driverServiceTracker != null) {
            this.driverServiceTracker.close();
            this.driverServiceTracker = null;
        }
        final BundleContext bundleContext = this.context.getBundleContext();
        final Filter filter;
        try {
            filter = FrameworkUtil.createFilter(
                    FilterUtil.simpleFilter(Driver.class, ConfigurationService.KURA_SERVICE_PID, driverId));
        } catch (InvalidSyntaxException e) {
            throw new IllegalArgumentException("Invalid Driver service filter", e);
        }
        this.driverServiceTracker = new SingleServiceTracker<>(bundleContext, filter, driver -> {
            if (driver == null) {
                unsetDriver();
            } else {
                setDriver(driver);
            }
        });
        this.driverServiceTracker.open();

        logger.debug("Attaching driver instance...Done");
    }

    /** {@inheritDoc} */
    @Override
    public AssetConfiguration getAssetConfiguration() {
        return this.config.getAssetConfiguration();
    }

    public void setDriver(final Driver driver) {

        final DriverState newState = new DriverState(driver);
        final DriverState oldState = this.driverState.getAndSet(newState);

        this.executor.runConfig(() -> {
            releaseDriverState(oldState);
            this.config.complete(getOCD(), this.context, getAssetChannelDescriptor(), newState.getDriver());
            final List<ChannelRecord> readRecords = this.config.getAllReadRecords();
            if (!readRecords.isEmpty()) {
                final PreparedRead preparedRead = newState.tryPrepareRead(readRecords);
                if (preparedRead != null) {
                    onPreparedReadCreated(preparedRead);
                }
            }
            updateChannelListenerRegistrations(this.channelListeners, this.config.getAssetConfiguration());
            newState.syncChannelListeners(this.channelListeners,
                    this.config.getAssetConfiguration().getAssetChannels());
        });
    }

    public void unsetDriver() {
        final DriverState oldState = this.driverState.getAndSet(null);

        if (oldState != null) {
            this.executor.runConfig(() -> releaseDriverState(oldState));
        }
    }

    private void releaseDriverState(final DriverState state) {
        if (state != null) {
            final PreparedRead preparedRead = state.getPreparedRead();
            if (preparedRead != null) {
                onPreparedReadReleased(preparedRead);
            }
            state.shutdown();
        }
    }

    public Driver getDriver() {
        final DriverState state = this.driverState.get();

        if (state == null) {
            return null;
        }

        return state.getDriver();
    }

    /** {@inheritDoc} */
    @Override
    public ComponentConfiguration getConfiguration() throws KuraException {

        final BaseAssetConfiguration current = this.config;
        final Map<String, Object> properties = new HashMap<>(current.getProperties());
        REGISTRATION_PROPERTIES.forEach(properties::remove);

        final String componentName = properties.get(ConfigurationService.KURA_SERVICE_PID).toString();

        Tocd ocd = current.getDefinition();

        if (ocd == null) {
            ocd = getOCD();
        }

        // Dynamic driver PASSWORD descriptors describe CM-backed Strings/containers too.
        // getAD() returns a copy. Only build a dictionary and index the descriptors
        // for conversion when the driver actually supplied stored passwords.
        List<AD> attributes = ocd.getAD();
        Hashtable<String, Object> encodedPasswords = null;
        if (attributes != null) {
            for (AD ad : attributes) {
                if (ad.getType() != Scalar.PASSWORD) {
                    continue;
                }
                Object value = properties.get(ad.getId());
                if (value != null && !(value instanceof Password) && !(value instanceof Password[])
                        && !CollectionsUtil.isPasswordCollection(value)) {
                    if (encodedPasswords == null) {
                        encodedPasswords = new Hashtable<>();
                    }
                    encodedPasswords.put(ad.getId(), value);
                }
            }
        }
        if (encodedPasswords != null) {
            properties.putAll(CollectionsUtil.dictionaryToMap(encodedPasswords, ocd));
        }
        ComponentConfigurationImpl result = new ComponentConfigurationImpl(componentName, ocd, properties);
        result.setLogicalPasswords(false);
        return result;
    }

    /**
     * Return the Factory PID of the component
     *
     * @return the factory PID
     */
    protected String getFactoryPid() {
        return CONF_PID;
    }

    protected String getKuraServicePid() {
        return this.config.getKuraServicePid();
    }

    protected String getKuraServiceName() throws KuraException {
        if (this.config.getProperties().get(ConfigurationService.KURA_SERVICE_NAME) == null) {
            return this.config.getKuraServicePid();
        }
        return this.config.getProperties().get(ConfigurationService.KURA_SERVICE_NAME).toString();
    }

    protected String getKuraServiceDesc() throws KuraException {
        if (this.config.getProperties().get(ConfigurationService.KURA_SERVICE_DESC) == null) {
            return getKuraServiceName();
        }
        return this.getKuraServicePid();
    }

    /** {@inheritDoc} */
    @Override
    public List<ChannelRecord> readAllChannels() throws KuraException {
        logger.debug("Reading asset channels...");

        final DriverState state = this.driverState.get();

        if (state == null) {
            throw new KuraException(KuraErrorCode.CONFIGURATION_ERROR, "Driver not attached");
        }

        final BaseAssetConfiguration conf = this.config;

        final List<ChannelRecord> channelRecords = unwrap(this.executor.runIO(() -> {
            final List<ChannelRecord> records;
            final PreparedRead preparedRead = state.getPreparedRead();
            if (preparedRead != null) {
                records = preparedRead.execute();
            } else {
                records = conf.getAllReadRecords();
                if (!records.isEmpty()) {
                    state.getDriver().read(records);
                }
            }
            return records;
        }));

        logger.debug("Reading asset channels...Done");
        return getFinalRecords(channelRecords, this.config.getAssetConfiguration().getAssetChannels());
    }

    private void validateChannel(final Channel channel, final EnumSet<ChannelType> allowedTypes,
            final String typeNotAllowedMessage) {
        if (channel == null) {
            throw new IllegalArgumentException("Channel not available");
        } else if (!allowedTypes.contains(channel.getType())) {
            throw new IllegalArgumentException(typeNotAllowedMessage);
        } else if (!channel.isEnabled()) {
            throw new IllegalArgumentException("Channel is not enabled");
        }
    }

    /** {@inheritDoc} */
    @Override
    public List<ChannelRecord> read(final Set<String> channelNames) throws KuraException {
        logger.debug("Reading asset channels...");

        final DriverState state = this.driverState.get();

        if (state == null) {
            throw new KuraException(KuraErrorCode.CONFIGURATION_ERROR, "Driver not attached");
        }

        final Map<String, Channel> channels = this.config.getAssetConfiguration().getAssetChannels();

        final List<ChannelRecord> channelRecords = new ArrayList<>(channelNames.size());
        final List<ChannelRecord> validRecords = new ArrayList<>(channelNames.size());

        for (final String name : channelNames) {

            final Channel channel = channels.get(name);
            try {
                validateChannel(channel, EnumSet.of(READ, READ_WRITE),
                        "Channel type not within expected types (READ or READ_WRITE)");
            } catch (Exception e) {
                final ChannelRecord channelRecord = ChannelRecord.createStatusRecord(name,
                        new ChannelStatus(FAILURE, e.getMessage(), e));
                channelRecord.setTimestamp(System.currentTimeMillis());
                channelRecords.add(channelRecord);
                continue;
            }

            final ChannelRecord channelRecord = ChannelRecordHelper.createModifiedChannelRecord(channel,
                    this.config.getRequestTimeOut());
            channel.createReadRecord();
            validRecords.add(channelRecord);
            channelRecords.add(channelRecord);
        }

        if (!validRecords.isEmpty()) {
            unwrap(this.executor.runIO(() -> {
                state.getDriver().read(validRecords);
                return null;
            }));
        }

        logger.debug("Reading asset channels...Done");
        return getFinalRecords(channelRecords, channels);
    }

    protected List<ChannelRecord> getFinalRecords(List<ChannelRecord> channelRecords, Map<String, Channel> channels) {
        channelRecords.stream().forEach(channelRecord -> {
            Channel channel = channels.get(channelRecord.getChannelName());

            if (shouldApplyScaleAndOffset(channelRecord, channel)) {
                applyScaleAndOffset(channelRecord, channel);
            }
        });

        return channelRecords;
    }

    private boolean shouldApplyScaleAndOffset(final ChannelRecord channelRecord, final Channel channel) {
        return !isNull(channelRecord) && //
                !isNull(channelRecord.getValueType()) && //
                !isNull(channelRecord.getValue()) && //
                (!channel.getValueScaleAsNumber().equals(1.0d) || !channel.getValueOffsetAsNumber().equals(0.0d));
    }

    @SuppressWarnings("unchecked")
    private void applyScaleAndOffset(final ChannelRecord channelRecord, final Channel channel) {
        final Number channelScale = channel.getValueScaleAsNumber();
        final Number channelOffset = channel.getValueOffsetAsNumber();

        switch (channel.getValueType()) {
        case DOUBLE:
        case FLOAT:
        case INTEGER:
        case LONG:
            TypedValue<? extends Number> newValue;
            if (channel.getScaleOffsetType() == ScaleOffsetType.DEFINED_BY_VALUE_TYPE) {
                newValue = calculateScaleAndOffsetByTypedValue((TypedValue<? extends Number>) channelRecord.getValue(),
                        channelScale, channelOffset);
            } else {
                newValue = calculateScaleAndOffset(channel.getValueType(),
                        (TypedValue<? extends Number>) channelRecord.getValue(), channel.getScaleOffsetType(),
                        channelScale, channelOffset);
            }

            channelRecord.setValue(newValue);
            break;
        case BOOLEAN:
        case BYTE_ARRAY:
        case STRING:
            // DO NOTHING
            break;
        default:
            throw new IllegalStateException("Unsupported channel type: " + channel.getValueType());
        }

    }

    // legacy method
    private TypedValue<? extends Number> calculateScaleAndOffsetByTypedValue(TypedValue<? extends Number> typedValue,
            Number scale, Number offset) {

        Number result;

        switch (typedValue.getType()) {
        case FLOAT:
            result = (float) typedValue.getValue() * scale.floatValue() + offset.floatValue();
            break;
        case DOUBLE:
            result = (double) typedValue.getValue() * scale.doubleValue() + offset.doubleValue();
            break;
        case INTEGER:
            result = (int) typedValue.getValue() * scale.intValue() + offset.intValue();
            break;
        case LONG:
            result = (long) typedValue.getValue() * scale.longValue() + offset.longValue();
            break;
        default:
            throw new IllegalArgumentException("Unknown value type" + typedValue.getType());
        }

        return toTypedValue(typedValue.getType(), result);

    }

    private TypedValue<? extends Number> calculateScaleAndOffset(DataType outputValueType,
            TypedValue<? extends Number> typedValue, ScaleOffsetType scaleOffsetType, Number scale, Number offset) {

        Number result = null;

        switch (scaleOffsetType) {
        case FLOAT:
            result = scale.floatValue() * typedValue.getValue().floatValue() + offset.floatValue();
            break;
        case DOUBLE:
            result = scale.doubleValue() * typedValue.getValue().doubleValue() + offset.doubleValue();
            break;
        case INTEGER:
            result = scale.intValue() * typedValue.getValue().intValue() + offset.intValue();
            break;
        case LONG:
            result = scale.longValue() * typedValue.getValue().longValue() + offset.longValue();
            break;
        default:
            throw new IllegalArgumentException("Invalid scale/offset type");
        }

        return toTypedValue(outputValueType, result);

    }

    private static TypedValue<? extends Number> toTypedValue(final DataType type, final Number value) {
        Objects.requireNonNull(type, "type cannot be null");
        Objects.requireNonNull(value, "value cannot be null");

        switch (type) {
        case DOUBLE:
            return TypedValues.newDoubleValue(value.doubleValue());
        case FLOAT:
            return TypedValues.newFloatValue(value.floatValue());
        case INTEGER:
            return TypedValues.newIntegerValue(value.intValue());
        case LONG:
            return TypedValues.newLongValue(value.longValue());
        default:
            throw new IllegalArgumentException(value + " cannot be converted into a TypedValue of type " + type);
        }

    }

    public boolean hasReadChannels() {
        return this.config.hasReadChannels();
    }

    /** {@inheritDoc} */
    @Override
    public synchronized void registerChannelListener(final String channelName, final ChannelListener channelListener)
            throws KuraException {
        requireNonNull(channelName, "Channel name cannot be null");
        requireNonNull(channelListener, "Asset Listener cannot be null");

        logger.debug("Registering Channel Listener for monitoring...");
        final Map<String, Channel> channels = this.config.getAssetConfiguration().getAssetChannels();

        final Channel channel = channels.get(channelName);

        if (channel == null) {
            throw new IllegalArgumentException("Channel not found");
        }

        final ChannelListenerHolder reg = new ChannelListenerHolder(channel, channelListener);

        if (this.channelListeners.contains(reg)) {
            return;
        }

        this.channelListeners.add(reg);

        final DriverState state = this.driverState.get();

        if (state == null) {
            return;
        }

        this.executor.runConfig(() -> state.syncChannelListeners(this.channelListeners, channels));
    }

    /** {@inheritDoc} */
    @Override
    public synchronized void unregisterChannelListener(final ChannelListener channelListener) throws KuraException {
        requireNonNull(channelListener, "Asset Listener cannot be null");

        final Iterator<ChannelListenerHolder> i = this.channelListeners.iterator();

        while (i.hasNext()) {
            final ChannelListenerHolder reg = i.next();
            if (reg.listener == channelListener) {
                i.remove();
            }
        }

        final DriverState state = this.driverState.get();

        if (state == null) {
            return;
        }

        final Map<String, Channel> channels = this.config.getAssetConfiguration().getAssetChannels();

        this.executor.runConfig(() -> state.syncChannelListeners(this.channelListeners, channels));
    }

    protected void onPreparedReadCreated(PreparedRead preparedRead) {
        // intended to be overridden by subclasses
    }

    protected void onPreparedReadReleased(PreparedRead preparedRead) {
        // intended to be overridden by subclasses
    }

    public BaseAssetExecutor getBaseAssetExecutor() {
        return this.executor;
    }

    protected BaseAssetExecutor initBaseAssetExecutor() {

        return new BaseAssetExecutor(serialExecutor(IO_THREADS), serialExecutor(CONFIG_THREADS));
    }

    private static ThreadPoolExecutor serialExecutor(ThreadFactory threads) {
        // One FIFO per asset and operation type. A virtual worker drains a burst then
        // exits immediately. Idle assets retain neither a worker nor a platform thread.
        return new ThreadPoolExecutor(0, 1, 0L, TimeUnit.MILLISECONDS, new LinkedBlockingQueue<>(), threads);
    }

    /** {@inheritDoc} */
    @Override
    public void write(final List<ChannelRecord> channelRecords) throws KuraException {
        logger.debug("Writing to channels...");

        final DriverState state = this.driverState.get();

        if (state == null) {
            throw new KuraException(KuraErrorCode.CONFIGURATION_ERROR, "Driver not attached");
        }

        final Map<String, Channel> channels = this.config.getAssetConfiguration().getAssetChannels();

        final List<ChannelRecord> validRecords = new ArrayList<>(channelRecords.size());

        for (final ChannelRecord channelRecord : channelRecords) {
            final String channelName = channelRecord.getChannelName();

            final Channel channel = channels.get(channelName);
            try {
                validateChannel(channel, EnumSet.of(WRITE, READ_WRITE),
                        "Channel type not within expected types (WRITE or READ_WRITE)");
            } catch (Exception e) {
                channelRecord.setChannelStatus(new ChannelStatus(FAILURE, e.getMessage(), e));
                channelRecord.setTimestamp(System.currentTimeMillis());
                continue;
            }

            final Map<String, Object> channelConfig = new HashMap<>(channel.getConfiguration());
            channelConfig.put("request.timeout", this.config.getRequestTimeOut());
            channelRecord.setChannelConfig(channelConfig);
            validRecords.add(channelRecord);
        }

        if (!validRecords.isEmpty()) {
            unwrap(this.executor.runIO(() -> {
                state.getDriver().write(validRecords);
                return null;
            }));
        }
        logger.debug("Writing to channels...Done");
    }

    private static <T> T unwrap(final CompletableFuture<T> future) throws KuraException {
        try {
            return future.get();
        } catch (final ExecutionException e) {
            final Throwable cause = e.getCause();
            throw new KuraException(KuraErrorCode.CONNECTION_FAILED, cause, cause.getMessage());
        } catch (final Exception e) {
            throw new KuraException(KuraErrorCode.CONNECTION_FAILED, e, e.getMessage());
        }
    }

    protected boolean isChannelListenerValid(final ChannelListenerHolder reg, final Channel channel) {
        return channel != null;
    }

    protected void updateChannelListenerRegistrations(final Set<ChannelListenerHolder> listeners,
            final AssetConfiguration config) {
        final Map<String, Channel> channels = config.getAssetChannels();

        final Iterator<ChannelListenerHolder> i = listeners.iterator();

        while (i.hasNext()) {
            final ChannelListenerHolder reg = i.next();

            if (!isChannelListenerValid(reg, channels.get(reg.getChannelName()))) {
                i.remove();
            }
        }
    }

    @SuppressWarnings("unchecked")
    protected List<Tad> getAssetChannelDescriptor() {
        return (List<Tad>) BaseChannelDescriptor.get().getDescriptor();
    }

    protected Tocd getOCD() {
        return new BaseAssetOCD();
    }

    @Override
    public String toString() {
        return "BaseAsset [Asset Configuration=" + this.config + "]";
    }

    protected class ChannelListenerHolder implements ChannelListener {

        private final ChannelListener listener;
        private final Channel channel;

        public ChannelListenerHolder(Channel channel, ChannelListener listener) {
            this.channel = channel;
            this.listener = listener;
        }

        public String getChannelName() {
            return this.channel.getName();
        }

        public ChannelListener getChannelListener() {
            return this.listener;
        }

        @Override
        public void onChannelEvent(ChannelEvent event) {
            final ChannelRecord originaRecord = event.getChannelRecord();

            if (shouldApplyScaleAndOffset(originaRecord, this.channel)) {
                final ChannelRecord cloned = cloneRecord(originaRecord);

                applyScaleAndOffset(cloned, this.channel);

                this.listener.onChannelEvent(new ChannelEvent(cloned));
            } else {
                this.listener.onChannelEvent(event);
            }
        }

        private ChannelRecord cloneRecord(final ChannelRecord originalRecord) {
            final ChannelRecord clonedRecord = ChannelRecord.createReadRecord(originalRecord.getChannelName(),
                    originalRecord.getValueType());

            if (originalRecord.getValue() != null) {
                clonedRecord.setValue(originalRecord.getValue());
            }

            if (originalRecord.getChannelConfig() != null) {
                clonedRecord.setChannelConfig(originalRecord.getChannelConfig());
            }

            if (originalRecord.getChannelStatus() != null) {
                clonedRecord.setChannelStatus(originalRecord.getChannelStatus());
            }

            clonedRecord.setTimestamp(originalRecord.getTimestamp());

            return clonedRecord;
        }

        @Override
        public int hashCode() {
            final int prime = 31;
            int result = 1;
            result = prime * result + (this.channel.getName() == null ? 0 : this.channel.getName().hashCode());
            result = prime * result + (this.listener == null ? 0 : this.listener.hashCode());
            return result;
        }

        @Override
        public boolean equals(Object obj) {
            if (this == obj) {
                return true;
            }
            if (obj == null || getClass() != obj.getClass()) {
                return false;
            }
            ChannelListenerHolder other = (ChannelListenerHolder) obj;

            return Objects.equals(this.channel.getName(), other.channel.getName()) && this.listener == other.listener;
        }
    }
}
