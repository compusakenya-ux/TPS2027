/**
 * Decision 2027 — Elections Control HQ
 * Dual 2D Interactive Map (Google Maps Platform + Leaflet Dark Fallback)
 * + Interactive Three.js 3D Kenya Electoral Telemetry Command View
 */

(function (global) {
    'use strict';

    const esc = (v) => (global.D2027Auth ? global.D2027Auth.escapeHtml(v) : String(v ?? ''));

    // Stylized Kenya National Border outline (lat, lng) for 3D holographic base
    const KENYA_OUTLINE = [
        [4.62, 35.95], [4.45, 37.90], [3.95, 41.88], [1.65, 40.98],
        [-1.65, 41.55], [-2.55, 40.80], [-4.05, 39.68], [-4.68, 39.20],
        [-3.05, 37.65], [-1.05, 34.12], [0.10, 33.95], [1.10, 34.45],
        [2.85, 34.95], [4.25, 34.05], [4.62, 35.95]
    ];

    const BOMAS_COORDS = { lat: -1.335, lng: 36.768 };

    // Map Projection Helpers (Kenya centered at lat 0.35, lng 37.9)
    function latLngTo3D(lat, lng) {
        const x = (lng - 37.9) * 2.55;
        const z = -(lat - 0.35) * 2.55;
        return { x, z };
    }

    function colorForParty(party, fallback) {
        if (fallback && /^#[0-9a-fA-F]{3,8}$/.test(fallback)) return fallback;
        const p = String(party || '').toUpperCase();
        if (p.includes('UDA')) return '#FFD700';
        if (p.includes('LLM') || p.includes('LINDA')) return '#4169E1';
        if (p.includes('ODM')) return '#FF8C00';
        if (p.includes('DCP')) return '#228B22';
        if (p.includes('WIPER')) return '#9333EA';
        if (p.includes('JUBILEE')) return '#EF4444';
        if (p.includes('ANC')) return '#14B8A6';
        if (p.includes('FORD')) return '#10B981';
        return '#64748b';
    }

    function colorForVotingTurnout(turnoutPct, bioPct) {
        if (!turnoutPct || turnoutPct <= 0) return '#334155';
        if (bioPct >= 85 && turnoutPct >= 45) return '#10b981';
        if (turnoutPct >= 30) return '#06b6d4';
        if (bioPct < 75) return '#f59e0b';
        return '#3b82f6';
    }

    const Map3DController = {
        viewMode: '2d', // '2d' | '3d'
        appMode: 'voting', // 'voting' | 'counting'
        seat: 'presidential',
        counties: [],
        onCountyInspect: null,

        // 2D Map State
        isGoogleMaps: false,
        googleMap: null,
        googleInfoWindow: null,
        googleMarkers: {},
        leafletMap: null,
        leafletMarkers: {},

        // Three.js 3D State
        threeInit: false,
        webglSupported: true,
        scene: null,
        camera: null,
        renderer: null,
        raycaster: null,
        pointer: { x: -999, y: -999, inside: false },
        pillarMeshes: [],
        pillarMap: {},
        arcGroups: [],
        pulseParticles: [],
        bomasRing: null,
        animFrameId: null,
        autoRotate: true,
        hoveredCounty: null,
        orbit: {
            theta: 0.42,
            phi: 0.88,
            radius: 25,
            targetTheta: 0.42,
            targetPhi: 0.88,
            targetRadius: 25,
            targetX: 0,
            targetZ: 0,
            isDragging: false,
            lastX: 0,
            lastY: 0,
            dragDistance: 0
        },

        async init(config = {}, onCountyInspect = null) {
            this.onCountyInspect = onCountyInspect;
            await this.init2DMap(config.googleMapsApiKey || '');
            this.bindViewToggle();
            this.bind3DControls();
        },

        bindViewToggle() {
            const btn2D = document.getElementById('btn-view-2d');
            const btn3D = document.getElementById('btn-view-3d');
            if (btn2D) btn2D.addEventListener('click', () => this.setViewMode('2d'));
            if (btn3D) btn3D.addEventListener('click', () => this.setViewMode('3d'));
        },

        bind3DControls() {
            const btnAuto = document.getElementById('btn-3d-autorotate');
            const btnNairobi = document.getElementById('btn-3d-nairobi');
            const btnReset = document.getElementById('btn-3d-reset');

            if (btnAuto) {
                btnAuto.addEventListener('click', () => {
                    this.autoRotate = !this.autoRotate;
                    btnAuto.innerHTML = this.autoRotate
                        ? '<i class="fa fa-rotate"></i> Orbit: ON'
                        : '<i class="fa fa-pause"></i> Orbit: OFF';
                });
            }
            if (btnNairobi) {
                btnNairobi.addEventListener('click', () => {
                    const pos = latLngTo3D(BOMAS_COORDS.lat, BOMAS_COORDS.lng);
                    this.orbit.targetX = pos.x;
                    this.orbit.targetZ = pos.z;
                    this.orbit.targetRadius = 11;
                    this.orbit.targetPhi = 0.72;
                    this.autoRotate = false;
                });
            }
            if (btnReset) {
                btnReset.addEventListener('click', () => this.resetCamera());
            }
        },

        setViewMode(mode) {
            this.viewMode = mode === '3d' ? '3d' : '2d';
            const el2d = document.getElementById('kenyaMap');
            const el3d = document.getElementById('kenya3DContainer');
            const btn2d = document.getElementById('btn-view-2d');
            const btn3d = document.getElementById('btn-view-3d');

            if (btn2d) btn2d.classList.toggle('active', this.viewMode === '2d');
            if (btn3d) btn3d.classList.toggle('active', this.viewMode === '3d');

            if (this.viewMode === '3d') {
                if (el2d) el2d.style.display = 'none';
                if (el3d) el3d.style.display = 'block';
                if (!this.threeInit) {
                    this.init3DScene();
                }
                this.resize3D();
                this.update3DPillars();
            } else {
                if (el3d) el3d.style.display = 'none';
                if (el2d) el2d.style.display = 'block';
                this.invalidate2DSize();
            }
        },

        invalidate2DSize() {
            if (this.isGoogleMaps && this.googleMap && global.google?.maps) {
                global.google.maps.event.trigger(this.googleMap, 'resize');
            } else if (this.leafletMap) {
                setTimeout(() => this.leafletMap.invalidateSize(), 120);
            }
        },

        // ================= 2D MAP INITIALIZATION =================
        loadGoogleMapsScript(apiKey) {
            return new Promise((resolve, reject) => {
                if (global.google && global.google.maps) {
                    resolve();
                    return;
                }
                const script = document.createElement('script');
                script.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(apiKey)}&v=weekly&libraries=maps,marker`;
                script.async = true;
                script.onload = () => resolve();
                script.onerror = () => reject(new Error('Google Maps JS API failed to load'));
                document.head.appendChild(script);
            });
        },

        async init2DMap(apiKey) {
            const container = document.getElementById('kenyaMap');
            const badge = document.getElementById('gmaps-status-badge');
            if (!container) return;

            if (apiKey) {
                try {
                    await this.loadGoogleMapsScript(apiKey);
                    const { Map, InfoWindow } = await global.google.maps.importLibrary('maps');
                    await global.google.maps.importLibrary('marker');

                    this.googleMap = new Map(container, {
                        center: { lat: 0.35, lng: 37.9 },
                        zoom: 6.3,
                        mapId: 'DECISION_2027_KENYA_DARK',
                        backgroundColor: '#060914',
                        disableDefaultUI: false,
                        mapTypeControl: false,
                        streetViewControl: false
                    });
                    this.googleInfoWindow = new InfoWindow();
                    this.isGoogleMaps = true;
                    if (badge) {
                        badge.innerHTML = '<i class="fa-brands fa-google"></i> Google Maps Platform';
                    }
                    return;
                } catch (err) {
                    console.warn('Google Maps fallback to Leaflet:', err);
                }
            }

            // Leaflet Dark Fallback
            if (typeof global.L !== 'undefined') {
                this.leafletMap = global.L.map(container, {
                    center: [0.35, 37.9],
                    zoom: 6,
                    minZoom: 5,
                    maxZoom: 14,
                    zoomControl: true
                });

                global.L.tileLayer('https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png', {
                    attribution: '&copy; OpenStreetMap &copy; CARTO',
                    subdomains: 'abcd',
                    maxZoom: 19
                }).addTo(this.leafletMap);

                if (badge) {
                    badge.innerHTML = '<i class="fa fa-layer-group"></i> Leaflet Dark GIS';
                }
            } else {
                container.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;color:var(--text-muted);">Map engine initializing...</div>';
            }
        },

        // ================= UPDATE DATA (BOTH 2D & 3D) =================
        updateData(counties, appMode, seat) {
            this.counties = Array.isArray(counties) ? counties : [];
            this.appMode = appMode || 'voting';
            this.seat = seat || 'presidential';

            this.update2DMarkers();
            if (this.threeInit) {
                this.update3DPillars();
            }
        },

        buildConicGradient(c) {
            if (this.appMode === 'voting') {
                const bio = Number(c.biometric_identified || 0);
                const man = Number(c.manual_identified || 0);
                const total = bio + man;
                if (total <= 0) return '#334155';
                const bioDeg = (bio / total) * 360;
                return `conic-gradient(#10b981 0deg ${bioDeg.toFixed(1)}deg, #f59e0b ${bioDeg.toFixed(1)}deg 360deg)`;
            }

            const cands = Array.isArray(c.candidates) ? c.candidates : [];
            const totalVotes = cands.reduce((acc, item) => acc + Number(item.votes || 0), 0);
            if (totalVotes <= 0) return '#334155';

            let angle = 0;
            const segs = [];
            cands.forEach((cand) => {
                const v = Number(cand.votes || 0);
                if (v <= 0) return;
                const next = angle + (v / totalVotes) * 360;
                const col = colorForParty(cand.party, cand.party_color);
                segs.push(`${col} ${angle.toFixed(1)}deg ${next.toFixed(1)}deg`);
                angle = next;
            });
            return segs.length ? `conic-gradient(${segs.join(', ')})` : '#334155';
        },

        renderCountyPopupHtml(c) {
            const totalStations = Number(c.total_stations || 0);
            const opened = Number(c.stations_opened || 0);
            const closed = Number(c.stations_closed || 0);
            const transmitted = Number(c.stations_transmitted || 0);
            const reg = Number(c.registered_voters || 0);
            const ballots = Number(c.total_ballots_cast || 0);
            const turnout = Number(c.turnout_pct || 0).toFixed(1);

            let bodyHtml = '';
            if (this.appMode === 'voting') {
                const bio = Number(c.biometric_identified || 0);
                const man = Number(c.manual_identified || 0);
                const bioPct = ballots > 0 ? ((bio / ballots) * 100).toFixed(1) : '0.0';
                const manPct = ballots > 0 ? ((man / ballots) * 100).toFixed(1) : '0.0';
                bodyHtml = `
                    <div class="popup-row"><span>Stations Opened</span><strong>${opened.toLocaleString()} / ${totalStations.toLocaleString()}</strong></div>
                    <div class="popup-row"><span>Stations Closed</span><strong>${closed.toLocaleString()}</strong></div>
                    <div class="popup-row"><span style="color:#34d399;">Biometric (KIEMS)</span><strong>${bio.toLocaleString()} (${bioPct}%)</strong></div>
                    <div class="popup-row"><span style="color:#fbbf24;">Manual ID</span><strong>${man.toLocaleString()} (${manPct}%)</strong></div>
                `;
            } else {
                const cands = Array.isArray(c.candidates) ? c.candidates : [];
                const rows = cands.map((cand) => {
                    const col = colorForParty(cand.party, cand.party_color);
                    const pct = Number(cand.percentage || 0).toFixed(1);
                    return `
                        <div class="popup-row">
                            <span style="display:flex;align-items:center;gap:0.35rem;">
                                <span style="width:9px;height:9px;border-radius:2px;background:${esc(col)};"></span>
                                <strong>${esc(cand.name)}</strong> (${esc(cand.party)})
                            </span>
                            <span><strong>${pct}%</strong> (${Number(cand.votes || 0).toLocaleString()})</span>
                        </div>
                    `;
                }).join('');
                bodyHtml = `
                    <div style="font-size:0.76rem;color:#9ca3af;margin-bottom:0.5rem;">
                        Transmitted: <strong>${transmitted.toLocaleString()} / ${totalStations.toLocaleString()}</strong>
                    </div>
                    ${rows || '<div style="font-size:0.78rem;color:#9ca3af;">Awaiting transmitted tallies...</div>'}
                `;
            }

            return `
                <div class="popup-box">
                    <div class="popup-title">${esc(c.name)} County (${esc(c.code)})</div>
                    ${bodyHtml}
                    <div style="margin-top:0.55rem;padding-top:0.45rem;border-top:1px solid rgba(255,255,255,0.1);font-size:0.78rem;">
                        Registered: <strong>${reg.toLocaleString()}</strong> • Turnout: <strong>${turnout}%</strong>
                    </div>
                    <div style="margin-top:0.55rem;">
                        <button type="button" class="sim-btn active" style="width:100%;justify-content:center;font-size:0.74rem;" data-drill-county-id="${esc(c.id)}">
                            <i class="fa fa-building-columns"></i> Inspect ${esc(c.name)} Stations
                        </button>
                    </div>
                </div>
            `;
        },

        update2DMarkers() {
            const counties = this.counties;
            if (!counties.length) return;

            counties.forEach((c) => {
                const lat = Number(c.lat);
                const lng = Number(c.lng);
                if (!Number.isFinite(lat) || !Number.isFinite(lng)) return;

                const totalStations = Math.max(1, Number(c.total_stations || 1));
                const badgeVal = this.appMode === 'voting'
                    ? `${Math.round((Number(c.stations_opened || 0) / totalStations) * 100)}%`
                    : `${Math.round((Number(c.stations_transmitted || 0) / totalStations) * 100)}%`;
                const gradient = this.buildConicGradient(c);

                // Google Maps branch
                if (this.isGoogleMaps && this.googleMap && global.google?.maps) {
                    const key = String(c.id);
                    if (!this.googleMarkers[key]) {
                        const wrapper = document.createElement('div');
                        wrapper.className = 'county-marker-wrapper';
                        const pin = document.createElement('div');
                        pin.className = 'pie-pin';
                        pin.style.background = gradient;
                        const badge = document.createElement('div');
                        badge.className = 'pie-center-badge';
                        badge.textContent = badgeVal;
                        pin.appendChild(badge);
                        const label = document.createElement('div');
                        label.className = 'county-name-tag';
                        label.textContent = c.name;
                        wrapper.appendChild(pin);
                        wrapper.appendChild(label);

                        const marker = new global.google.maps.marker.AdvancedMarkerElement({
                            map: this.googleMap,
                            position: { lat, lng },
                            title: `${c.name} County (${c.code})`,
                            content: wrapper
                        });

                        marker.addListener('click', () => {
                            const latest = this.googleMarkers[key]?.county || c;
                            this.googleInfoWindow.setContent(this.renderCountyPopupHtml(latest));
                            this.googleInfoWindow.open({ anchor: marker, map: this.googleMap });
                            setTimeout(() => this.bindPopupButtons(), 60);
                        });

                        this.googleMarkers[key] = { marker, pin, badge, county: c };
                    } else {
                        const entry = this.googleMarkers[key];
                        entry.pin.style.background = gradient;
                        entry.badge.textContent = badgeVal;
                        entry.county = c;
                    }
                    return;
                }

                // Leaflet branch
                if (this.leafletMap && typeof global.L !== 'undefined') {
                    const key = String(c.id);
                    if (!this.leafletMarkers[key]) {
                        const icon = global.L.divIcon({
                            className: 'county-marker-wrapper',
                            html: `
                                <div class="pie-pin" id="lpin-${esc(c.code)}" style="background:${gradient};">
                                    <div class="pie-center-badge" id="lbadge-${esc(c.code)}">${esc(badgeVal)}</div>
                                </div>
                                <div class="county-name-tag">${esc(c.name)}</div>
                            `,
                            iconSize: [56, 72],
                            iconAnchor: [28, 36]
                        });
                        const marker = global.L.marker([lat, lng], { icon }).addTo(this.leafletMap);
                        marker.bindPopup(() => {
                            const latest = this.leafletMarkers[key]?.county || c;
                            return this.renderCountyPopupHtml(latest);
                        }, { maxWidth: 320 });
                        marker.on('popupopen', () => this.bindPopupButtons());
                        this.leafletMarkers[key] = { marker, county: c };
                    } else {
                        const entry = this.leafletMarkers[key];
                        entry.county = c;
                        const pinEl = document.getElementById(`lpin-${c.code}`);
                        const badgeEl = document.getElementById(`lbadge-${c.code}`);
                        if (pinEl) pinEl.style.background = gradient;
                        if (badgeEl) badgeEl.textContent = badgeVal;
                        if (entry.marker.isPopupOpen()) {
                            entry.marker.setPopupContent(this.renderCountyPopupHtml(c));
                            this.bindPopupButtons();
                        }
                    }
                }
            });
        },

        bindPopupButtons() {
            document.querySelectorAll('[data-drill-county-id]').forEach((btn) => {
                if (btn.dataset.bound === '1') return;
                btn.dataset.bound = '1';
                btn.addEventListener('click', () => {
                    const cid = Number(btn.getAttribute('data-drill-county-id'));
                    if (typeof this.onCountyInspect === 'function' && cid) {
                        this.onCountyInspect(cid);
                    }
                });
            });
        },

        jumpToCounty(countyId) {
            const c = this.counties.find((item) => String(item.id) === String(countyId));
            if (!c) return;
            const lat = Number(c.lat);
            const lng = Number(c.lng);

            if (this.viewMode === '3d') {
                const pos = latLngTo3D(lat, lng);
                this.orbit.targetX = pos.x;
                this.orbit.targetZ = pos.z;
                this.orbit.targetRadius = 11.5;
                this.orbit.targetPhi = 0.72;
                this.autoRotate = false;
                return;
            }

            if (this.isGoogleMaps && this.googleMap) {
                this.googleMap.panTo({ lat, lng });
                this.googleMap.setZoom(8.3);
                const entry = this.googleMarkers[String(c.id)];
                if (entry) {
                    this.googleInfoWindow.setContent(this.renderCountyPopupHtml(c));
                    this.googleInfoWindow.open({ anchor: entry.marker, map: this.googleMap });
                    setTimeout(() => this.bindPopupButtons(), 60);
                }
            } else if (this.leafletMap) {
                this.leafletMap.setView([lat, lng], 8);
                const entry = this.leafletMarkers[String(c.id)];
                if (entry) entry.marker.openPopup();
            }
        },

        resetCamera() {
            if (this.viewMode === '3d') {
                this.orbit.targetTheta = 0.42;
                this.orbit.targetPhi = 0.88;
                this.orbit.targetRadius = 25;
                this.orbit.targetX = 0;
                this.orbit.targetZ = 0;
                this.autoRotate = true;
                const btnAuto = document.getElementById('btn-3d-autorotate');
                if (btnAuto) btnAuto.innerHTML = '<i class="fa fa-rotate"></i> Orbit: ON';
                return;
            }
            if (this.isGoogleMaps && this.googleMap) {
                this.googleMap.panTo({ lat: 0.35, lng: 37.9 });
                this.googleMap.setZoom(6.3);
            } else if (this.leafletMap) {
                this.leafletMap.setView([0.35, 37.9], 6);
            }
        },

        // ================= THREE.JS 3D KENYA TELEMETRY ENGINE =================
        init3DScene() {
            this.threeInit = true;
            const container = document.getElementById('kenya3DContainer');
            const canvasHost = document.getElementById('kenya3DCanvasHost');
            if (!container || !canvasHost) return;

            if (typeof global.THREE === 'undefined') {
                this.render3DFallback(canvasHost, 'Three.js library loading or offline — showing 2.5D telemetry grid.');
                return;
            }

            const THREE = global.THREE;
            try {
                const width = Math.max(320, container.clientWidth);
                const height = Math.max(320, container.clientHeight);

                this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'high-performance' });
                this.renderer.setSize(width, height);
                this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
                canvasHost.innerHTML = '';
                canvasHost.appendChild(this.renderer.domElement);

                this.scene = new THREE.Scene();
                this.scene.fog = new THREE.FogExp2(0x060914, 0.016);

                this.camera = new THREE.PerspectiveCamera(44, width / height, 0.1, 200);
                this.raycaster = new THREE.Raycaster();

                // Command Center Lighting
                const ambient = new THREE.AmbientLight(0xcbd5e1, 0.85);
                this.scene.add(ambient);

                const keyLight = new THREE.DirectionalLight(0xffd700, 1.1);
                keyLight.position.set(14, 24, 16);
                this.scene.add(keyLight);

                const rimLight = new THREE.DirectionalLight(0x38bdf8, 0.85);
                rimLight.position.set(-16, 15, -14);
                this.scene.add(rimLight);

                // Holographic Dark-Navy Grid Floor
                const grid = new THREE.GridHelper(32, 32, 0x1e3a8a, 0x111a3b);
                grid.position.y = -0.02;
                this.scene.add(grid);

                // Subtle Dark Disc Base
                const basePlate = new THREE.Mesh(
                    new THREE.CylinderGeometry(15.5, 16, 0.18, 64),
                    new THREE.MeshStandardMaterial({
                        color: 0x0b1026,
                        roughness: 0.75,
                        metalness: 0.35
                    })
                );
                basePlate.position.y = -0.12;
                this.scene.add(basePlate);

                // Stylized Kenya Border Outline glowing in gold
                const outlinePts = KENYA_OUTLINE.map(([lat, lng]) => {
                    const p = latLngTo3D(lat, lng);
                    return new THREE.Vector3(p.x, 0.05, p.z);
                });
                const borderLine = new THREE.Line(
                    new THREE.BufferGeometry().setFromPoints(outlinePts),
                    new THREE.LineBasicMaterial({ color: 0xffd700, transparent: true, opacity: 0.72 })
                );
                this.scene.add(borderLine);

                // Subtle Kenya Territory Fill Plane (extruded silhouette)
                const kenyaShape = new THREE.Shape();
                KENYA_OUTLINE.forEach(([lat, lng], i) => {
                    const p = latLngTo3D(lat, lng);
                    if (i === 0) kenyaShape.moveTo(p.x, -p.z);
                    else kenyaShape.lineTo(p.x, -p.z);
                });
                const territoryGeo = new THREE.ShapeGeometry(kenyaShape);
                const territoryMat = new THREE.MeshBasicMaterial({
                    color: 0x151c3d,
                    transparent: true,
                    opacity: 0.72,
                    side: THREE.DoubleSide
                });
                const territoryMesh = new THREE.Mesh(territoryGeo, territoryMat);
                territoryMesh.rotation.x = -Math.PI / 2;
                territoryMesh.position.y = 0.02;
                this.scene.add(territoryMesh);

                // Equator Reference Line (lat = 0)
                const eqA = latLngTo3D(0, 33.5);
                const eqB = latLngTo3D(0, 42.3);
                const equator = new THREE.Line(
                    new THREE.BufferGeometry().setFromPoints([
                        new THREE.Vector3(eqA.x, 0.04, eqA.z),
                        new THREE.Vector3(eqB.x, 0.04, eqB.z)
                    ]),
                    new THREE.LineBasicMaterial({ color: 0x10b981, transparent: true, opacity: 0.35 })
                );
                this.scene.add(equator);

                // Bomas of Kenya (Nairobi) National Tallying Beacon
                const bomasPos = latLngTo3D(BOMAS_COORDS.lat, BOMAS_COORDS.lng);
                const beaconBeam = new THREE.Mesh(
                    new THREE.CylinderGeometry(0.06, 0.14, 7.2, 16),
                    new THREE.MeshBasicMaterial({ color: 0xffd700, transparent: true, opacity: 0.38 })
                );
                beaconBeam.position.set(bomasPos.x, 3.6, bomasPos.z);
                this.scene.add(beaconBeam);

                const ringGeo = new THREE.RingGeometry(0.45, 0.65, 32);
                const ringMat = new THREE.MeshBasicMaterial({
                    color: 0xffd700,
                    transparent: true,
                    opacity: 0.85,
                    side: THREE.DoubleSide
                });
                this.bomasRing = new THREE.Mesh(ringGeo, ringMat);
                this.bomasRing.rotation.x = -Math.PI / 2;
                this.bomasRing.position.set(bomasPos.x, 0.09, bomasPos.z);
                this.scene.add(this.bomasRing);

                this.bind3DInteraction(container);
                window.addEventListener('resize', () => this.resize3D());
                this.start3DLoop();
            } catch (err) {
                console.warn('WebGL unavailable, activating 2.5D telemetry fallback:', err);
                this.webglSupported = false;
                this.render3DFallback(canvasHost, 'WebGL hardware acceleration unavailable — showing interactive 2.5D telemetry map.');
            }
        },

        render3DFallback(host, note) {
            this.webglSupported = false;
            const counties = this.counties || [];
            const cards = counties.slice(0, 47).map((c) => {
                const col = this.appMode === 'voting'
                    ? colorForVotingTurnout(c.turnout_pct, c.total_ballots_cast > 0 ? (c.biometric_identified / c.total_ballots_cast) * 100 : 100)
                    : colorForParty(c.leader?.party, c.leader?.party_color);
                const h = Math.max(12, Math.min(100, Number(c.turnout_pct || 0) * 1.1 + 14));
                return `
                    <div style="display:flex;flex-direction:column;align-items:center;gap:4px;cursor:pointer;" data-fb-county="${esc(c.id)}" title="${esc(c.name)}: ${Number(c.turnout_pct || 0).toFixed(1)}% turnout">
                        <div style="width:14px;height:${h}px;border-radius:4px 4px 0 0;background:${esc(col)};box-shadow:0 0 10px ${esc(col)}88;"></div>
                        <span style="font-size:0.62rem;color:#9ca3af;max-width:44px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(c.name)}</span>
                    </div>
                `;
            }).join('');

            host.innerHTML = `
                <div style="height:100%;display:flex;flex-direction:column;justify-content:space-between;padding:3.5rem 1.25rem 3rem 1.25rem;overflow-y:auto;">
                    <div style="font-size:0.78rem;color:#9ca3af;text-align:center;">${esc(note)}</div>
                    <div style="display:flex;align-items:flex-end;justify-content:center;flex-wrap:wrap;gap:0.55rem;padding:1rem 0;">
                        ${cards || '<div style="color:#9ca3af;">Loading 47 counties...</div>'}
                    </div>
                </div>
            `;
            host.querySelectorAll('[data-fb-county]').forEach((el) => {
                el.addEventListener('click', () => {
                    const cid = Number(el.getAttribute('data-fb-county'));
                    if (typeof this.onCountyInspect === 'function' && cid) this.onCountyInspect(cid);
                });
            });
        },

        update3DPillars() {
            if (!this.webglSupported) {
                const host = document.getElementById('kenya3DCanvasHost');
                if (host) this.render3DFallback(host, 'Interactive 2.5D County Telemetry Bars (WebGL fallback)');
                return;
            }
            if (!this.scene || typeof global.THREE === 'undefined') return;
            const THREE = global.THREE;
            const bomasPos = latLngTo3D(BOMAS_COORDS.lat, BOMAS_COORDS.lng);

            // Clear old arcs & particles cleanly before rebuilding active arcs
            this.arcGroups.forEach((obj) => this.scene.remove(obj));
            this.arcGroups = [];
            this.pulseParticles = [];

            const maxVotes = Math.max(1, ...this.counties.map((c) => Number(c.total_ballots_cast || 0)));

            this.counties.forEach((c) => {
                const lat = Number(c.lat);
                const lng = Number(c.lng);
                if (!Number.isFinite(lat) || !Number.isFinite(lng)) return;

                const key = String(c.id);
                const pos = latLngTo3D(lat, lng);
                const ballots = Number(c.total_ballots_cast || 0);
                const turnout = Number(c.turnout_pct || 0);
                const bio = Number(c.biometric_identified || 0);
                const bioPct = ballots > 0 ? (bio / ballots) * 100 : 100;

                const hexColor = this.appMode === 'voting'
                    ? colorForVotingTurnout(turnout, bioPct)
                    : colorForParty(c.leader?.party, c.leader?.party_color);

                // Scale height dynamically by turnout & volume
                const normVol = ballots / maxVotes;
                const targetHeight = Math.max(0.45, 0.55 + (turnout / 100) * 4.4 + normVol * 2.6);

                if (!this.pillarMap[key]) {
                    const pad = new THREE.Mesh(
                        new THREE.CylinderGeometry(0.32, 0.36, 0.08, 6),
                        new THREE.MeshStandardMaterial({
                            color: 0x1e293b,
                            emissive: new THREE.Color(hexColor),
                            emissiveIntensity: 0.25
                        })
                    );
                    pad.position.set(pos.x, 0.06, pos.z);
                    this.scene.add(pad);

                    const pillarGeo = new THREE.CylinderGeometry(0.18, 0.24, 1.0, 6);
                    pillarGeo.translate(0, 0.5, 0); // Anchor bottom at y = 0
                    const pillarMat = new THREE.MeshStandardMaterial({
                        color: new THREE.Color(hexColor),
                        emissive: new THREE.Color(hexColor),
                        emissiveIntensity: 0.52,
                        roughness: 0.25,
                        metalness: 0.45
                    });
                    const mesh = new THREE.Mesh(pillarGeo, pillarMat);
                    mesh.position.set(pos.x, 0.1, pos.z);
                    mesh.scale.y = 0.45;
                    mesh.userData = { county: c, targetHeight };
                    this.scene.add(mesh);

                    this.pillarMeshes.push(mesh);
                    this.pillarMap[key] = { mesh, pad };
                } else {
                    const { mesh, pad } = this.pillarMap[key];
                    mesh.userData.county = c;
                    mesh.userData.targetHeight = targetHeight;
                    mesh.material.color.set(hexColor);
                    mesh.material.emissive.set(hexColor);
                    pad.material.emissive.set(hexColor);
                }

                // Add animated curved telemetry arc toward Bomas of Kenya for active reporting counties
                const activeCount = this.appMode === 'voting'
                    ? Number(c.stations_opened || 0)
                    : Number(c.stations_transmitted || 0);
                const distToBomas = Math.hypot(pos.x - bomasPos.x, pos.z - bomasPos.z);

                if (activeCount > 0 && distToBomas > 0.6 && this.pulseParticles.length < 22) {
                    const start = new THREE.Vector3(pos.x, targetHeight + 0.12, pos.z);
                    const end = new THREE.Vector3(bomasPos.x, 0.35, bomasPos.z);
                    const mid = new THREE.Vector3(
                        (start.x + end.x) * 0.5,
                        Math.max(start.y, 2.2) + distToBomas * 0.32,
                        (start.z + end.z) * 0.5
                    );
                    const curve = new THREE.QuadraticBezierCurve3(start, mid, end);
                    const arcPts = curve.getPoints(28);
                    const arcLine = new THREE.Line(
                        new THREE.BufferGeometry().setFromPoints(arcPts),
                        new THREE.LineBasicMaterial({
                            color: new THREE.Color(hexColor),
                            transparent: true,
                            opacity: 0.28
                        })
                    );
                    this.scene.add(arcLine);
                    this.arcGroups.push(arcLine);

                    const particle = new THREE.Mesh(
                        new THREE.SphereGeometry(0.11, 8, 8),
                        new THREE.MeshBasicMaterial({ color: 0xffffff })
                    );
                    this.scene.add(particle);
                    this.arcGroups.push(particle);
                    this.pulseParticles.push({
                        mesh: particle,
                        curve,
                        t: Math.random(),
                        speed: 0.0045 + Math.random() * 0.0055
                    });
                }
            });

            // Update 3D HUD subtitle
            const hudMode = document.getElementById('hud-3d-mode-label');
            if (hudMode) {
                hudMode.textContent = this.appMode === 'voting'
                    ? '3D Voting Mode • Biometric (KIEMS) & Turnout Pillars'
                    : `3D Counting Mode • ${this.seat.replace('_', ' ').toUpperCase()} Race Pillars`;
            }
        },

        bind3DInteraction(container) {
            const tooltip = document.getElementById('tooltip-3d');

            const updatePointer = (clientX, clientY) => {
                const rect = container.getBoundingClientRect();
                this.pointer.x = ((clientX - rect.left) / rect.width) * 2 - 1;
                this.pointer.y = -((clientY - rect.top) / rect.height) * 2 + 1;
                this.pointer.inside = true;

                if (tooltip && this.hoveredCounty) {
                    const left = Math.min(rect.width - 250, Math.max(12, clientX - rect.left + 16));
                    const top = Math.min(rect.height - 150, Math.max(12, clientY - rect.top + 16));
                    tooltip.style.left = `${left}px`;
                    tooltip.style.top = `${top}px`;
                }
            };

            container.addEventListener('pointerdown', (e) => {
                if (e.target.closest('.hud-3d-controls')) return;
                this.orbit.isDragging = true;
                this.orbit.lastX = e.clientX;
                this.orbit.lastY = e.clientY;
                this.orbit.dragDistance = 0;
            });

            window.addEventListener('pointermove', (e) => {
                if (this.viewMode !== '3d') return;
                if (this.orbit.isDragging) {
                    const dx = e.clientX - this.orbit.lastX;
                    const dy = e.clientY - this.orbit.lastY;
                    this.orbit.lastX = e.clientX;
                    this.orbit.lastY = e.clientY;
                    this.orbit.dragDistance += Math.hypot(dx, dy);
                    this.orbit.targetTheta -= dx * 0.007;
                    this.orbit.targetPhi = Math.max(0.28, Math.min(1.42, this.orbit.targetPhi - dy * 0.007));
                    this.autoRotate = false;
                }
            });

            window.addEventListener('pointerup', () => {
                this.orbit.isDragging = false;
            });

            container.addEventListener('mousemove', (e) => {
                updatePointer(e.clientX, e.clientY);
            });

            container.addEventListener('mouseleave', () => {
                this.pointer.inside = false;
                this.hoveredCounty = null;
                if (tooltip) tooltip.style.display = 'none';
            });

            container.addEventListener('click', (e) => {
                if (e.target.closest('.hud-3d-controls')) return;
                if (this.orbit.dragDistance > 6) return;
                if (this.hoveredCounty && typeof this.onCountyInspect === 'function') {
                    this.onCountyInspect(this.hoveredCounty.id);
                }
            });

            container.addEventListener('wheel', (e) => {
                e.preventDefault();
                this.orbit.targetRadius = Math.max(8, Math.min(42, this.orbit.targetRadius + e.deltaY * 0.015));
            }, { passive: false });
        },

        render3DTooltip(c) {
            const tooltip = document.getElementById('tooltip-3d');
            if (!tooltip || !c) return;

            const totalStns = Number(c.total_stations || 0);
            const ballots = Number(c.total_ballots_cast || 0);
            const turnout = Number(c.turnout_pct || 0).toFixed(1);

            let detailRows = '';
            if (this.appMode === 'voting') {
                const bio = Number(c.biometric_identified || 0);
                const man = Number(c.manual_identified || 0);
                const bioPct = ballots > 0 ? ((bio / ballots) * 100).toFixed(1) : '0.0';
                detailRows = `
                    <div>Stations Opened: <strong>${Number(c.stations_opened || 0).toLocaleString()} / ${totalStns.toLocaleString()}</strong></div>
                    <div>Biometric (KIEMS): <strong style="color:#34d399;">${bio.toLocaleString()} (${bioPct}%)</strong></div>
                    <div>Manual ID: <strong style="color:#fbbf24;">${man.toLocaleString()}</strong></div>
                `;
            } else {
                const leader = c.leader || {};
                detailRows = `
                    <div>Stations Transmitted: <strong>${Number(c.stations_transmitted || 0).toLocaleString()} / ${totalStns.toLocaleString()}</strong></div>
                    <div>Leading: <strong style="color:#FFD700;">${esc(leader.name || 'Awaiting Tally')}</strong> (${esc(leader.party || '-')})</div>
                    <div>Votes Cast: <strong>${ballots.toLocaleString()}</strong></div>
                `;
            }

            tooltip.innerHTML = `
                <div style="font-weight:800;color:#FFD700;border-bottom:1px solid rgba(255,255,255,0.12);padding-bottom:4px;margin-bottom:5px;">
                    ${esc(c.name)} County (${esc(c.code)})
                </div>
                ${detailRows}
                <div style="margin-top:4px;color:#9ca3af;font-size:0.72rem;">
                    Turnout: <strong>${turnout}%</strong> • Click pillar to inspect stations
                </div>
            `;
            tooltip.style.display = 'block';
        },

        resize3D() {
            if (!this.webglSupported || !this.renderer || !this.camera) return;
            const container = document.getElementById('kenya3DContainer');
            if (!container || container.clientWidth <= 0 || container.clientHeight <= 0) return;
            this.camera.aspect = container.clientWidth / container.clientHeight;
            this.camera.updateProjectionMatrix();
            this.renderer.setSize(container.clientWidth, container.clientHeight);
        },

        start3DLoop() {
            const clockStart = performance.now();
            const tick = () => {
                this.animFrameId = requestAnimationFrame(tick);
                if (this.viewMode !== '3d' || !this.renderer || !this.scene || !this.camera) return;

                const elapsed = (performance.now() - clockStart) * 0.001;

                if (this.autoRotate && !this.orbit.isDragging) {
                    this.orbit.targetTheta += 0.0022;
                }

                // Smooth camera damping
                this.orbit.theta += (this.orbit.targetTheta - this.orbit.theta) * 0.08;
                this.orbit.phi += (this.orbit.targetPhi - this.orbit.phi) * 0.08;
                this.orbit.radius += (this.orbit.targetRadius - this.orbit.radius) * 0.08;

                const sinPhi = Math.sin(this.orbit.phi);
                this.camera.position.set(
                    this.orbit.targetX + this.orbit.radius * sinPhi * Math.sin(this.orbit.theta),
                    this.orbit.radius * Math.cos(this.orbit.phi),
                    this.orbit.targetZ + this.orbit.radius * sinPhi * Math.cos(this.orbit.theta)
                );
                this.camera.lookAt(this.orbit.targetX, 1.2, this.orbit.targetZ);

                // Smoothly interpolate pillar heights
                for (let i = 0; i < this.pillarMeshes.length; i++) {
                    const m = this.pillarMeshes[i];
                    const target = m.userData.targetHeight || 0.5;
                    m.scale.y += (target - m.scale.y) * 0.09;
                }

                // Pulse Bomas beacon ring
                if (this.bomasRing) {
                    const s = 1 + 0.35 * Math.sin(elapsed * 3.0);
                    this.bomasRing.scale.set(s, s, 1);
                    this.bomasRing.material.opacity = 0.5 + 0.35 * Math.cos(elapsed * 3.0);
                }

                // Advance telemetry pulse packets along curved Bezier arcs
                for (let i = 0; i < this.pulseParticles.length; i++) {
                    const p = this.pulseParticles[i];
                    p.t = (p.t + p.speed) % 1;
                    p.mesh.position.copy(p.curve.getPoint(p.t));
                }

                // Raycast hover inspection
                if (this.pointer.inside && this.raycaster && this.pillarMeshes.length) {
                    this.raycaster.setFromCamera(this.pointer, this.camera);
                    const hits = this.raycaster.intersectObjects(this.pillarMeshes, false);
                    const tooltip = document.getElementById('tooltip-3d');
                    if (hits.length > 0) {
                        const hitCounty = hits[0].object.userData.county;
                        if (hitCounty && (!this.hoveredCounty || this.hoveredCounty.id !== hitCounty.id)) {
                            this.hoveredCounty = hitCounty;
                            this.render3DTooltip(hitCounty);
                        }
                    } else if (this.hoveredCounty) {
                        this.hoveredCounty = null;
                        if (tooltip) tooltip.style.display = 'none';
                    }
                }

                this.renderer.render(this.scene, this.camera);
            };
            tick();
        }
    };

    global.D2027Map3D = Map3DController;
})(window);
