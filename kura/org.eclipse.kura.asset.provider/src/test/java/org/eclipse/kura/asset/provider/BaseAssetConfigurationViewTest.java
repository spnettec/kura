package org.eclipse.kura.asset.provider;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import java.util.*;
import org.eclipse.kura.configuration.Password;
import org.eclipse.kura.core.configuration.metatype.Tad;
import org.eclipse.kura.core.configuration.metatype.Tocd;
import org.eclipse.kura.core.configuration.metatype.Tscalar;
import org.eclipse.kura.internal.asset.provider.BaseAssetConfiguration;
import org.junit.jupiter.api.Test;

class BaseAssetConfigurationViewTest {
    @Test
    void scalarOnlyReadUsesOneDescriptorCopyAndRechecksTheNextDriverDefinition() throws Exception {
        var plain = spy(new Tocd());
        var field = new Tad();
        field.setId("point#value");
        field.setType(Tscalar.STRING);
        plain.addAD(field);
        var secured = new Tocd();
        var secret = new Tad();
        secret.setId("point#value");
        secret.setType(Tscalar.PASSWORD);
        secured.addAD(secret);
        var config = mock(BaseAssetConfiguration.class);
        when(config.getProperties()).thenReturn(Map.of("kura.service.pid", "asset", "point#value", "stored"));
        when(config.getDefinition()).thenReturn(plain, secured, plain);
        var asset = new BaseAsset();
        var source = BaseAsset.class.getDeclaredField("config");
        source.setAccessible(true);
        source.set(asset, config);

        assertEquals("stored", asset.getConfiguration().getConfigurationProperties().get("point#value"));
        verify(plain, times(1)).getAD();
        assertInstanceOf(Password.class, asset.getConfiguration().getConfigurationProperties().get("point#value"));
        assertEquals("stored", asset.getConfiguration().getConfigurationProperties().get("point#value"));
        verify(plain, times(2)).getAD();
    }

    @Test void nativeConfigurationViewExcludesRegistrationPropertiesAndRetainsBusinessIdentity() throws Exception {
        Map<String,Object> supplied=new HashMap<>(Map.of("kura.service.pid","owned.asset","service.pid","owned.cm",
                "service.factoryPid","org.eclipse.kura.wire.WireAsset","driver.pid","owned.driver",
                "request.timeout",10,"temperature#component.id",99,"temperature#+enabled",true));
        var runtime=List.of("component.id","component.name","service.id","service.bundleid","service.scope",
                "service.bundleLocation","objectClass","osgi.ds.satisfying.condition.target",
                "kura.ui.service.hide","kura.ui.toolsSorted");
        for(String name:runtime)supplied.put(name,"registration-only");
        var config=mock(BaseAssetConfiguration.class);when(config.getProperties()).thenReturn(supplied);
        var asset=new BaseAsset();var field=BaseAsset.class.getDeclaredField("config");field.setAccessible(true);field.set(asset,config);
        var view=asset.getConfiguration();assertEquals("owned.asset",view.getPid());
        var properties=view.getConfigurationProperties();
        for(String name:runtime)assertFalse(properties.containsKey(name),name);
        assertEquals("owned.cm",properties.get("service.pid"));
        assertEquals("org.eclipse.kura.wire.WireAsset",properties.get("service.factoryPid"));
        assertEquals("owned.driver",properties.get("driver.pid"));assertEquals(10,properties.get("request.timeout"));
        assertEquals(99,properties.get("temperature#component.id"));assertEquals(true,properties.get("temperature#+enabled"));
        properties.put("request.timeout",12);assertEquals(10,supplied.get("request.timeout"));
        for(String name:runtime)assertTrue(supplied.containsKey(name),"internal DS state is retained");
    }
}
