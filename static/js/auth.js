/**
 * Decision 2027 — Elections Control HQ
 * Authentication, CSRF Protection, RBAC Permission Gating & XSS-Safe Utilities
 */

(function (global) {
    'use strict';

    // ================= STRICT XSS SANITIZATION HELPERS =================
    const HTML_ESCAPE_MAP = {
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
        '`': '&#96;'
    };

    function escapeHtml(value) {
        if (value === null || value === undefined) return '';
        return String(value).replace(/[&<>"'`]/g, (ch) => HTML_ESCAPE_MAP[ch]);
    }

    function safeUrl(url, fallback = '') {
        if (!url || typeof url !== 'string') return fallback;
        const trimmed = url.trim();
        if (
            (trimmed.startsWith('/') && !trimmed.startsWith('//')) ||
            trimmed.startsWith('https://') ||
            trimmed.startsWith('http://')
        ) {
            return trimmed;
        }
        return fallback;
    }

    function formatMarkdownSafe(rawText) {
        // Strictly escape HTML FIRST so zero raw HTML/JS can ever execute
        let safe = escapeHtml(rawText || '');
        safe = safe
            .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
            .replace(/\*(.+?)\*/g, '<em>$1</em>')
            .replace(/`([^`]+)`/g, '<code style="background:rgba(255,255,255,0.08);padding:0.1rem 0.3rem;border-radius:4px;">$1</code>')
            .replace(/^[\*\-]\s+(.+)$/gm, '<li style="margin-left:1.25rem;margin-bottom:0.2rem;">$1</li>')
            .replace(/\n\n/g, '<br/><br/>')
            .replace(/\n/g, '<br/>');
        return safe;
    }

    // ================= CSRF TOKEN & SECURE API FETCH =================
    function getCookie(name) {
        const prefix = name + '=';
        const parts = (document.cookie || '').split(';');
        for (let i = 0; i < parts.length; i++) {
            const c = parts[i].trim();
            if (c.startsWith(prefix)) {
                return decodeURIComponent(c.slice(prefix.length));
            }
        }
        return '';
    }

    let cachedCsrfToken = '';

    function getCsrfToken() {
        const fromCookie = getCookie('d2027_csrf_token') || getCookie('csrf_token');
        if (fromCookie) {
            cachedCsrfToken = fromCookie;
            return fromCookie;
        }
        const meta = document.querySelector('meta[name="csrf-token"]');
        if (meta && meta.content) {
            cachedCsrfToken = meta.content;
            return meta.content;
        }
        return cachedCsrfToken;
    }

    function setCsrfToken(token) {
        if (token) cachedCsrfToken = String(token);
    }

    async function apiFetch(url, options = {}) {
        const method = (options.method || 'GET').toUpperCase();
        const headers = new Headers(options.headers || {});

        if (!(options.body instanceof FormData) && options.body !== undefined && !headers.has('Content-Type')) {
            headers.set('Content-Type', 'application/json');
        }

        if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
            const csrf = getCsrfToken();
            if (csrf) {
                headers.set('X-CSRF-Token', csrf);
            }
        }

        const res = await fetch(url, {
            ...options,
            method,
            headers,
            credentials: 'same-origin'
        });

        const contentType = res.headers.get('content-type') || '';
        let payload = null;
        if (contentType.includes('application/json')) {
            payload = await res.json().catch(() => null);
        } else if (!res.ok) {
            payload = { detail: await res.text().catch(() => res.statusText) };
        }

        if (res.status === 401 && !url.includes('/api/auth/login') && window.location.pathname !== '/login') {
            window.location.href = '/login';
            throw new Error('Authentication required. Redirecting to login...');
        }

        if (!res.ok) {
            const detail =
                (payload && (payload.detail || payload.message || payload.error)) ||
                `HTTP ${res.status} ${res.statusText}`;
            const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
            err.status = res.status;
            err.payload = payload;
            throw err;
        }

        return payload !== null ? payload : res;
    }

    // ================= RBAC PERMISSION MATRIX (DEFENSE-IN-DEPTH) =================
    const ROLE_DESCRIPTIONS = {
        PA: 'Party Agent (Polling Station)',
        CPA1: 'Constituency Party Agent',
        CPA2: 'County Party Agent',
        NCA: 'National Centre Admin'
    };

    const FALLBACK_MATRIX = {
        voting_record_post: ['PA'],
        voting_record_get: ['PA', 'CPA1', 'CPA2', 'NCA'],
        voting_record_put: ['PA', 'CPA1'],
        voting_record_delete: ['NCA'],
        votes_count_post: ['PA', 'CPA1'],
        votes_count_get: ['PA', 'CPA1', 'CPA2', 'NCA'],
        votes_count_put: ['PA', 'CPA1'],
        votes_count_delete: ['NCA'],
        form_image_upload: ['PA', 'CPA1'],
        form_image_delete: ['PA', 'CPA1'],
        tally_transmit: ['PA', 'CPA1'],
        audit_trail_get: ['CPA2', 'NCA'],
        audit_trail_pdf: ['CPA2', 'NCA'],
        manage_users: ['NCA']
    };

    const AuthState = {
        user: null,
        permissions: {}
    };

    const PERM_ALIASES = {
        voting_record_post: 'voting_record:post',
        voting_record_get: 'voting_record:get',
        voting_record_put: 'voting_record:put',
        voting_record_delete: 'voting_record:delete',
        votes_count_post: 'votes_count:post',
        votes_count_get: 'votes_count:get',
        votes_count_put: 'votes_count:put',
        votes_count_delete: 'votes_count:delete',
        form_image_upload: 'form_image:upload',
        form_image_delete: 'form_image:delete',
        tally_transmit: 'votes_count:transmit',
        audit_trail_get: 'audit_trail:get',
        audit_trail_pdf: 'audit_trail:print_pdf',
        manage_users: 'user_management:manage'
    };

    function normalizePermissions(user) {
        const role = (user && user.role) ? String(user.role).toUpperCase() : '';
        const serverPerms = (user && user.permissions) || null;
        const normalized = {};

        Object.keys(FALLBACK_MATRIX).forEach((aliasKey) => {
            const serverKey = PERM_ALIASES[aliasKey] || aliasKey;
            let allowed = FALLBACK_MATRIX[aliasKey].includes(role);
            if (Array.isArray(serverPerms)) {
                allowed = serverPerms.includes(serverKey) || serverPerms.includes(aliasKey);
            } else if (serverPerms && typeof serverPerms === 'object') {
                if (serverKey in serverPerms) allowed = Boolean(serverPerms[serverKey]);
                else if (aliasKey in serverPerms) allowed = Boolean(serverPerms[aliasKey]);
            }
            normalized[aliasKey] = allowed;
            normalized[serverKey] = allowed;
        });

        // Also mirror any extra keys returned by the backend
        if (serverPerms && typeof serverPerms === 'object' && !Array.isArray(serverPerms)) {
            Object.keys(serverPerms).forEach((k) => {
                normalized[k] = Boolean(serverPerms[k]);
            });
        }

        return normalized;
    }

    function hasPermission(permKey) {
        if (!AuthState.user) return false;
        if (permKey in AuthState.permissions) {
            return Boolean(AuthState.permissions[permKey]);
        }
        const role = String(AuthState.user.role || '').toUpperCase();
        return Boolean(FALLBACK_MATRIX[permKey] && FALLBACK_MATRIX[permKey].includes(role));
    }

    function hasRole(...roles) {
        if (!AuthState.user) return false;
        const role = String(AuthState.user.role || '').toUpperCase();
        return roles.map((r) => r.toUpperCase()).includes(role);
    }

    async function loadCurrentUser() {
        const data = await apiFetch('/api/auth/me');
        const user = data.user || data;
        if (data.csrf_token) setCsrfToken(data.csrf_token);
        AuthState.user = user;
        AuthState.permissions = normalizePermissions(user);
        renderHeaderUser(user);
        applyRbacDomVisibility();
        return user;
    }

    function renderHeaderUser(user) {
        if (!user) return;
        const nameEl = document.getElementById('user-name');
        const avatarEl = document.getElementById('user-avatar');
        const roleBadgeEl = document.getElementById('user-role-badge');
        const scopeEl = document.getElementById('user-scope-label');
        const ncaBtn = document.getElementById('btn-nca-admin');

        const displayName = user.full_name || user.username || 'Officer';
        const role = String(user.role || 'PA').toUpperCase();
        const initials = displayName
            .split(/\s+/)
            .filter(Boolean)
            .slice(0, 2)
            .map((p) => p[0].toUpperCase())
            .join('') || role;

        if (nameEl) nameEl.textContent = displayName;
        if (avatarEl) avatarEl.textContent = initials;
        if (roleBadgeEl) {
            const safeRoleClass = role.replace(/[^A-Z0-9_-]/g, '') || 'PA';
            roleBadgeEl.textContent = role;
            roleBadgeEl.className = `role-badge role-${safeRoleClass}`;
        }
        if (scopeEl) {
            let scopeText = ROLE_DESCRIPTIONS[role] || role;
            if (user.station_name || user.station_code) {
                scopeText = `Station: ${user.station_code || user.station_name}`;
            } else if (user.constituency_name) {
                scopeText = `Constituency: ${user.constituency_name}`;
            } else if (user.county_name) {
                scopeText = `County: ${user.county_name}`;
            } else if (role === 'NCA') {
                scopeText = 'National Command (47 Counties)';
            }
            scopeEl.textContent = scopeText;
        }
        if (ncaBtn) {
            ncaBtn.style.display = hasPermission('manage_users') ? 'inline-flex' : 'none';
        }
    }

    function applyRbacDomVisibility() {
        // Declarative RBAC gating via data-perm attributes
        document.querySelectorAll('[data-perm]').forEach((el) => {
            const required = el.getAttribute('data-perm');
            const allowed = hasPermission(required);
            if (el.getAttribute('data-perm-mode') === 'disable') {
                el.disabled = !allowed;
                el.title = allowed ? '' : `Restricted: requires permission (${required})`;
            } else {
                el.style.display = allowed ? '' : 'none';
            }
        });
    }

    async function logoutUser() {
        try {
            await apiFetch('/api/auth/logout', { method: 'POST' });
        } catch (_err) {
            // Even if session already expired, redirect to login cleanly
        }
        window.location.href = '/login';
    }

    // ================= LOGIN PAGE INITIALIZATION =================
    function initLoginPage() {
        const form = document.getElementById('login-form');
        if (!form) return;

        const errBox = document.getElementById('login-error');
        const submitBtn = document.getElementById('btn-login-submit');
        const usernameInput = document.getElementById('login-username');
        const passwordInput = document.getElementById('login-password');

        // Bind demo credential quick-fill buttons
        document.querySelectorAll('[data-demo-user]').forEach((card) => {
            card.addEventListener('click', () => {
                const u = card.getAttribute('data-demo-user') || '';
                const p = card.getAttribute('data-demo-pass') || '';
                if (usernameInput) usernameInput.value = u;
                if (passwordInput) passwordInput.value = p;
                if (errBox) errBox.style.display = 'none';
                document.querySelectorAll('.demo-role-card').forEach((c) => {
                    c.style.borderColor = '';
                });
                card.style.borderColor = '#FFD700';
            });
        });

        form.addEventListener('submit', async (e) => {
            e.preventDefault();
            if (errBox) {
                errBox.style.display = 'none';
                errBox.textContent = '';
            }
            const username = (usernameInput ? usernameInput.value : '').trim();
            const password = passwordInput ? passwordInput.value : '';

            if (!username || !password) {
                if (errBox) {
                    errBox.textContent = 'Please enter both username/email and password.';
                    errBox.style.display = 'block';
                }
                return;
            }

            if (submitBtn) {
                submitBtn.disabled = true;
                submitBtn.innerHTML = '<i class="fa fa-spinner fa-spin"></i> Authenticating...';
            }

            try {
                const data = await apiFetch('/api/auth/login', {
                    method: 'POST',
                    body: JSON.stringify({ username, password })
                });
                if (data && data.csrf_token) setCsrfToken(data.csrf_token);
                window.location.href = '/';
            } catch (err) {
                if (errBox) {
                    errBox.textContent = err.message || 'Invalid credentials. Please try again.';
                    errBox.style.display = 'block';
                }
                if (submitBtn) {
                    submitBtn.disabled = false;
                    submitBtn.innerHTML = '<i class="fa fa-shield-halved"></i> Sign In to Control HQ';
                }
            }
        });
    }

    // ================= NCA RBAC USER ALLOCATION MODAL =================
    async function loadRbacUsers() {
        if (!hasPermission('manage_users')) return;
        const tbody = document.getElementById('rbac-users-tbody');
        if (!tbody) return;

        tbody.innerHTML = '<tr><td colspan="5" style="text-align:center;color:var(--text-muted);padding:1.25rem;"><i class="fa fa-spinner fa-spin"></i> Loading personnel roster...</td></tr>';
        try {
            const data = await apiFetch('/api/auth/users');
            const users = Array.isArray(data) ? data : (data.users || data.items || []);
            if (!users.length) {
                tbody.innerHTML = '<tr><td colspan="5" style="text-align:center;color:var(--text-muted);padding:1.25rem;">No users registered.</td></tr>';
                return;
            }

            tbody.innerHTML = users.map((u) => {
                const roleRaw = String(u.role || 'PA').toUpperCase();
                const role = escapeHtml(roleRaw);
                const roleCls = roleRaw.replace(/[^A-Z0-9_-]/g, '') || 'PA';
                const scopeParts = [];
                if (u.county_id) scopeParts.push(`County #${escapeHtml(u.county_id)}`);
                if (u.constituency_id) scopeParts.push(`Const #${escapeHtml(u.constituency_id)}`);
                if (u.station_id) scopeParts.push(`Stn #${escapeHtml(u.station_id)}`);
                const scopeStr = scopeParts.length ? scopeParts.join(' / ') : (role === 'NCA' ? 'National' : 'Unscoped');
                return `
                    <tr>
                        <td>
                            <div style="font-weight:700;">${escapeHtml(u.full_name || u.username)}</div>
                            <div style="font-size:0.74rem;color:var(--text-muted);">${escapeHtml(u.username)} • ${escapeHtml(u.email)}</div>
                        </td>
                        <td><span class="role-badge role-${roleCls}">${role}</span></td>
                        <td style="font-size:0.8rem;color:var(--text-muted);">${scopeStr}</td>
                        <td><span class="status-pill ${u.is_active !== false ? 'status-verified' : 'status-pending'}">${u.is_active !== false ? 'ACTIVE' : 'DISABLED'}</span></td>
                        <td>
                            <div style="display:flex;gap:0.35rem;align-items:center;">
                                <select class="form-control" style="padding:0.25rem 0.45rem;font-size:0.76rem;" data-user-role-select="${escapeHtml(u.id)}">
                                    <option value="PA" ${role === 'PA' ? 'selected' : ''}>PA</option>
                                    <option value="CPA1" ${role === 'CPA1' ? 'selected' : ''}>CPA1</option>
                                    <option value="CPA2" ${role === 'CPA2' ? 'selected' : ''}>CPA2</option>
                                    <option value="NCA" ${role === 'NCA' ? 'selected' : ''}>NCA</option>
                                </select>
                                <button type="button" class="sim-btn active" style="padding:0.28rem 0.55rem;font-size:0.72rem;" data-save-role-id="${escapeHtml(u.id)}">
                                    Save
                                </button>
                            </div>
                        </td>
                    </tr>
                `;
            }).join('');

            tbody.querySelectorAll('[data-save-role-id]').forEach((btn) => {
                btn.addEventListener('click', async () => {
                    const uid = btn.getAttribute('data-save-role-id');
                    const sel = tbody.querySelector(`[data-user-role-select="${uid}"]`);
                    if (!sel) return;
                    try {
                        await apiFetch(`/api/auth/users/${encodeURIComponent(uid)}`, {
                            method: 'PUT',
                            body: JSON.stringify({ role: sel.value })
                        });
                        if (global.D2027Toast) global.D2027Toast(`Updated user #${uid} designation to ${sel.value}.`);
                        await loadRbacUsers();
                    } catch (err) {
                        if (global.D2027Toast) global.D2027Toast(err.message, true);
                    }
                });
            });
        } catch (err) {
            tbody.innerHTML = `<tr><td colspan="5" style="text-align:center;color:#f87171;padding:1.25rem;">${escapeHtml(err.message)}</td></tr>`;
        }
    }

    async function handleCreateRbacUser(e) {
        e.preventDefault();
        if (!hasPermission('manage_users')) return;
        const username = (document.getElementById('new-user-username')?.value || '').trim();
        const email = (document.getElementById('new-user-email')?.value || '').trim();
        const fullName = (document.getElementById('new-user-fullname')?.value || '').trim();
        const password = document.getElementById('new-user-password')?.value || '';
        const role = document.getElementById('new-user-role')?.value || 'PA';
        const countyIdRaw = document.getElementById('new-user-county')?.value || '';
        const constituencyIdRaw = document.getElementById('new-user-constituency')?.value || '';
        const stationIdRaw = document.getElementById('new-user-station')?.value || '';

        const body = {
            username,
            email,
            full_name: fullName,
            password,
            role,
            county_id: countyIdRaw ? Number(countyIdRaw) : null,
            constituency_id: constituencyIdRaw ? Number(constituencyIdRaw) : null,
            station_id: stationIdRaw ? Number(stationIdRaw) : null
        };

        try {
            await apiFetch('/api/auth/users', {
                method: 'POST',
                body: JSON.stringify(body)
            });
            e.target.reset();
            if (global.D2027Toast) global.D2027Toast(`Created ${role} account "${username}".`);
            await loadRbacUsers();
        } catch (err) {
            if (global.D2027Toast) global.D2027Toast(err.message, true);
        }
    }

    // Auto-initialize Login Page when present (zero inline scripts for strict CSP)
    if (typeof document !== 'undefined') {
        document.addEventListener('DOMContentLoaded', () => {
            if (document.getElementById('login-form')) {
                initLoginPage();
            }
        });
    }

    // Export cleanly to window.D2027Auth
    global.D2027Auth = {
        escapeHtml,
        safeUrl,
        formatMarkdownSafe,
        getCsrfToken,
        setCsrfToken,
        apiFetch,
        AuthState,
        ROLE_DESCRIPTIONS,
        hasPermission,
        hasRole,
        loadCurrentUser,
        applyRbacDomVisibility,
        logoutUser,
        initLoginPage,
        loadRbacUsers,
        handleCreateRbacUser
    };
})(window);
