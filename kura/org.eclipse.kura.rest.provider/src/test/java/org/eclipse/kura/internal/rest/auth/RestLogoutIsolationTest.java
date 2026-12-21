/* SPDX-License-Identifier: EPL-2.0 */
package org.eclipse.kura.internal.rest.auth;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

import jakarta.servlet.http.Cookie;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.servlet.http.HttpSession;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;

class RestLogoutIsolationTest {
    @Test
    void logoutInvalidatesOnlyTheLocalSessionEvenWhenTheCenterUsesTheSameHost() {
        var request = mock(HttpServletRequest.class);
        var response = mock(HttpServletResponse.class);
        var session = mock(HttpSession.class);
        var other = new Cookie("kura_session", "unrelated");
        when(request.getSession(false)).thenReturn(session);
        when(request.isSecure()).thenReturn(true);
        when(request.getCookies()).thenReturn(new Cookie[] { other, new Cookie("JSESSIONID", "local") });
        new RestSessionHelper(null).logout(request, response);
        verify(session).invalidate();
        var value = ArgumentCaptor.forClass(Cookie.class);
        verify(response, times(1)).addCookie(value.capture());
        assertEquals("JSESSIONID", value.getValue().getName());
        assertEquals(0, value.getValue().getMaxAge());
        assertTrue(value.getValue().isHttpOnly());
        assertTrue(value.getValue().getSecure());
        assertEquals("/", value.getValue().getPath());
        assertEquals("unrelated", other.getValue());
        assertEquals(-1, other.getMaxAge());
    }

    @Test
    void missingCookiesCannotPreventInvalidationAndLogoutDoesNotCreateASession() {
        var request = mock(HttpServletRequest.class);
        var response = mock(HttpServletResponse.class);
        var helper = new RestSessionHelper(null);
        helper.logout(request, response);
        verifyNoInteractions(response);
        verify(request, never()).getSession(true);
        var session = mock(HttpSession.class);
        when(request.getSession(false)).thenReturn(session);
        helper.logout(request, response);
        verify(session).invalidate();
    }
}
