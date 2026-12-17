/**
 * Decision 2027 — Elections Control HQ
 * Main Dual-Mode Command Center Application Controller
 * Modes: VOTING MODE & TRANSMISSION / COUNTING MODE (5 Elective Seats)
 */

(function (global) {
    'use strict';

    const Auth = global.D2027Auth;
    const Map3D = global.D2027Map3D;
    const esc = (v) => (Auth ? Auth.escapeHtml(v) : String(v ?? ''));
    const safeUrl = (u, fb) => (Auth ? Auth.safeUrl(u, fb) : fb);

    const FORM_TYPE_BY_SEAT = {
        presidential: 'Form 34A',
        mp: 'Form 35A',
        women_rep: 'Form 36A',
        governor: 'Form 37A',
        senator: 'Form 38A'
    };

    const SEAT_LABELS = {
        presidential: 'Presidential',
        governor: 'Governor',
        women_rep: 'County Women Rep',
        senator: 'Senator',
        mp: 'Member of Parliament (MP)'
    };

    const DEFAULT_AVATAR_BY_SEAT = {
        presidential: '/static/img/ruto-uda.svg',
        governor: '/static/img/governor-avatar.svg',
        women_rep: '/static/img/womenrep-avatar.svg',
        senator: '/static/img/senator-avatar.svg',
        mp: '/static/img/mp-avatar.svg'
    };

    const AppState = {
        config: null,
        mode: 'voting', // 'voting' | 'counting'
        seat: 'presidential', // 'presidential' | 'governor' | 'women_rep' | 'senator' | 'mp'
        seatCountyId: '',
        seatConstituencyId: '',
        activeTab: 'tab-map',

        counties: [],
        constituencies: [],
        stationsPage: 1,
        stationsTotalPages: 1,
        stationsLimit: 15,
        stationsCache: [],
        stationLookup: {},
        portalCandidates: [],

        simRunning: false,
        simSpeed: 1,

        hourlyChart: null,
        seatChart: null,
        chatHistory: []
    };

    // ================= TOAST NOTIFICATIONS =================
    let toastTimer = null;
    function showToast(msg, isError = false) {
        const box = document.getElementById('toast');
        const msgEl = document.getElementById('toast-msg');
        const iconEl = document.getElementById('toast-icon');
        if (!box || !msgEl) return;
        msgEl.textContent = String(msg || '');
        box.classList.toggle('toast-error', Boolean(isError));
        if (iconEl) {
            iconEl.className = isError ? 'fa fa-triangle-exclamation' : 'fa fa-circle-check';
            iconEl.style.color = isError ? '#ef4444' : '#FFD700';
        }
        box.classList.add('show');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => box.classList.remove('show'), 4000);
    }
    global.D2027Toast = showToast;

    // ================= AVATAR RESOLVER =================
    function resolveCandidateAvatar(cand, seat) {
        if (cand && cand.avatar_url) {
            const url = safeUrl(cand.avatar_url, '');
            if (url) return url;
        }
        const name = String(cand?.name || '').toLowerCase();
        const party = String(cand?.party || '').toUpperCase();
        if (cand?.is_others || name === 'others' || party === 'OTHERS') return '/static/img/others.svg';
        if (name.includes('ruto') || party === 'UDA') return '/static/img/ruto-uda.svg';
        if (name.includes('sifuna') || party === 'LLM') return '/static/img/sifuna-llm.svg';
        return DEFAULT_AVATAR_BY_SEAT[seat] || '/static/img/kenya-emblem.svg';
    }

    function safeHexColor(val, fallback = '#64748b') {
        return typeof val === 'string' && /^#[0-9a-fA-F]{3,8}$/.test(val.trim()) ? val.trim() : fallback;
    }

    function partyChipClass(party) {
        const p = String(party || '').toLowerCase();
        if (p.includes('uda')) return 'uda';
        if (p.includes('llm') || p.includes('linda')) return 'llm';
        if (p.includes('odm')) return 'odm';
        if (p.includes('dcp')) return 'dcp';
        if (p.includes('wiper')) return 'wiper';
        return 'others';
    }

    // ================= LIVE EAT CLOCK & AUG 10, 2027 COUNTDOWN =================
    function startClocks() {
        const targetTs = new Date('2027-08-10T06:00:00+03:00').getTime();

        const update = () => {
            const now = new Date();
            const clockEl = document.getElementById('clock-display');
            if (clockEl) {
                try {
                    const formatted = new Intl.DateTimeFormat('en-GB', {
                        timeZone: 'Africa/Nairobi',
                        hour: '2-digit',
                        minute: '2-digit',
                        second: '2-digit',
                        hour12: false
                    }).format(now);
                    clockEl.textContent = `${formatted} EAT`;
                } catch (_e) {
                    clockEl.textContent = now.toTimeString().slice(0, 8) + ' EAT';
                }
            }

            const cdEl = document.getElementById('election-countdown');
            if (cdEl) {
                const diff = targetTs - now.getTime();
                if (diff <= 0) {
                    cdEl.textContent = 'ELECTION DAY LIVE • AUG 10, 2027';
                } else {
                    const days = Math.floor(diff / 86400000);
                    const hrs = Math.floor((diff % 86400000) / 3600000);
                    const mins = Math.floor((diff % 3600000) / 60000);
                    cdEl.textContent = `Aug 10, 2027 • T-${days}d ${String(hrs).padStart(2, '0')}h ${String(mins).padStart(2, '0')}m`;
                }
            }
        };
        update();
        setInterval(update, 1000);
    }

    // ================= CHARTS INITIALIZATION =================
    function initCharts() {
        if (typeof global.Chart === 'undefined') return;

        const hourlyCanvas = document.getElementById('hourlyTurnoutChart');
        if (hourlyCanvas) {
            AppState.hourlyChart = new global.Chart(hourlyCanvas.getContext('2d'), {
                type: 'bar',
                data: {
                    labels: ['06:00', '07:00', '08:00', '09:00', '10:00', '11:00', '12:00', '13:00', '14:00', '15:00', '16:00', '17:00'],
                    datasets: [
                        {
                            label: 'Biometric (KIEMS)',
                            data: new Array(12).fill(0),
                            backgroundColor: 'rgba(16, 185, 129, 0.8)',
                            borderRadius: 4,
                            stack: 'hourly'
                        },
                        {
                            label: 'Manual ID',
                            data: new Array(12).fill(0),
                            backgroundColor: 'rgba(245, 158, 11, 0.85)',
                            borderRadius: 4,
                            stack: 'hourly'
                        }
                    ]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: {
                            labels: { color: '#cbd5e1', font: { size: 11 } }
                        }
                    },
                    scales: {
                        x: {
                            stacked: true,
                            grid: { display: false },
                            ticks: { color: '#9ca3af', font: { size: 10 } }
                        },
                        y: {
                            stacked: true,
                            beginAtZero: true,
                            grid: { color: 'rgba(255,255,255,0.06)' },
                            ticks: { color: '#9ca3af', font: { size: 10 } }
                        }
                    }
                }
            });
        }

        const seatCanvas = document.getElementById('seatDistributionChart');
        if (seatCanvas) {
            AppState.seatChart = new global.Chart(seatCanvas.getContext('2d'), {
                type: 'bar',
                data: {
                    labels: ['Candidate 1', 'Candidate 2', 'Others'],
                    datasets: [
                        {
                            label: 'Votes Counted',
                            data: [0, 0, 0],
                            backgroundColor: ['#FFD700', '#4169E1', '#64748b'],
                            borderRadius: 6
                        }
                    ]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: { legend: { display: false } },
                    scales: {
                        x: {
                            grid: { display: false },
                            ticks: { color: '#e2e8f0', font: { size: 11, weight: 'bold' } }
                        },
                        y: {
                            beginAtZero: true,
                            grid: { color: 'rgba(255,255,255,0.06)' },
                            ticks: { color: '#9ca3af', font: { size: 10 } }
                        }
                    }
                }
            });
        }
    }

    // ================= MODE SWITCHER (VOTING vs TRANSMISSION/COUNTING) =================
    async function setAppMode(mode) {
        AppState.mode = mode === 'counting' ? 'counting' : 'voting';
        const isVoting = AppState.mode === 'voting';

        // Header toggle buttons
        const btnV = document.getElementById('btn-mode-voting');
        const btnC = document.getElementById('btn-mode-counting');
        if (btnV) {
            btnV.classList.toggle('active', isVoting);
            btnV.classList.toggle('voting-active', isVoting);
        }
        if (btnC) {
            btnC.classList.toggle('active', !isVoting);
        }

        // Live badge & banner
        const liveTag = document.getElementById('live-mode-tag');
        if (liveTag) liveTag.textContent = isVoting ? 'VOTING LIVE' : 'COUNTING LIVE';

        const bannerSummary = document.getElementById('banner-mode-summary');
        if (bannerSummary) {
            bannerSummary.innerHTML = isVoting
                ? '<strong>Voting Mode Active:</strong> Monitoring KIEMS biometric vs manual ID &amp; hourly increments (06:00–17:00 EAT).'
                : `<strong>Transmission &amp; Counting Mode Active:</strong> Live ${esc(SEAT_LABELS[AppState.seat])} tallying &amp; statutory form verification across 47 Counties.`;
        }

        // Show/hide seat switcher & counting-only tabs
        const seatBar = document.getElementById('counting-seat-bar');
        if (seatBar) seatBar.style.display = isVoting ? 'none' : 'flex';

        document.querySelectorAll('.counting-only-tab').forEach((btn) => {
            btn.style.display = isVoting ? 'none' : 'inline-flex';
        });

        // If user was on a counting-only tab and switched back to voting, return to map tab
        if (isVoting && (AppState.activeTab === 'tab-stream' || AppState.activeTab === 'tab-portal')) {
            setActiveTab('tab-map');
        }

        // Swap side panels & map legends
        const sideVoting = document.getElementById('side-voting-panel');
        const sideCounting = document.getElementById('side-counting-panel');
        const legVoting = document.getElementById('map-legend-voting');
        const legCounting = document.getElementById('map-legend-counting');
        const tabMapLabel = document.getElementById('tab-map-label');
        const votingLedger = document.getElementById('voting-records-ledger-panel');

        if (sideVoting) sideVoting.style.display = isVoting ? 'block' : 'none';
        if (sideCounting) sideCounting.style.display = isVoting ? 'none' : 'block';
        if (legVoting) legVoting.style.display = isVoting ? 'flex' : 'none';
        if (legCounting) legCounting.style.display = isVoting ? 'none' : 'flex';
        if (tabMapLabel) {
            tabMapLabel.textContent = isVoting
                ? 'Live Map, 3D Telemetry & Hourly Turnout'
                : 'Live Map, 3D Tally View & Race Distribution';
        }
        if (votingLedger) votingLedger.style.display = isVoting ? 'block' : 'none';

        updateChatContextLabel();
        await Promise.all([refreshStats(), refreshCounties()]);
        if (!isVoting) {
            await Promise.all([refreshStream(), refreshTalliesQueue()]);
        } else {
            await refreshVotingRecords();
        }
    }

    // ================= ELECTIVE SEAT SWITCHER (5 SINGLE-SELECT SEATS) =================
    async function setElectiveSeat(seat) {
        AppState.seat = seat;
        document.querySelectorAll('.seat-btn').forEach((btn) => {
            btn.classList.toggle('active', btn.getAttribute('data-seat') === seat);
        });

        const countySel = document.getElementById('seat-county-select');
        const constSel = document.getElementById('seat-constituency-select');
        const formBadge = document.getElementById('seat-form-badge');
        const portalSeatSel = document.getElementById('tally-seat-select');

        if (formBadge) formBadge.textContent = FORM_TYPE_BY_SEAT[seat] || 'Form 34A';
        if (portalSeatSel && portalSeatSel.value !== seat) {
            portalSeatSel.value = seat;
            updatePortalFormLabels();
        }

        if (seat === 'presidential') {
            if (countySel) countySel.style.display = 'none';
            if (constSel) constSel.style.display = 'none';
            AppState.seatCountyId = '';
            AppState.seatConstituencyId = '';
        } else if (seat === 'governor' || seat === 'women_rep' || seat === 'senator') {
            if (countySel) {
                countySel.style.display = 'inline-block';
                if (!countySel.value && AppState.counties.length > 0) {
                    const defaultCounty = AppState.counties.find((c) => c.code === '047') || AppState.counties[0];
                    countySel.value = String(defaultCounty.id);
                    AppState.seatCountyId = String(defaultCounty.id);
                }
            }
            if (constSel) constSel.style.display = 'none';
            AppState.seatConstituencyId = '';
        } else if (seat === 'mp') {
            if (countySel) {
                countySel.style.display = 'inline-block';
                if (!countySel.value && AppState.counties.length > 0) {
                    const defaultCounty = AppState.counties.find((c) => c.code === '047') || AppState.counties[0];
                    countySel.value = String(defaultCounty.id);
                    AppState.seatCountyId = String(defaultCounty.id);
                }
            }
            if (constSel) {
                constSel.style.display = 'inline-block';
                await populateConstituencyDropdown('seat-constituency-select', AppState.seatCountyId, true);
                AppState.seatConstituencyId = constSel.value || '';
            }
        }

        const bannerSummary = document.getElementById('banner-mode-summary');
        if (bannerSummary && AppState.mode === 'counting') {
            bannerSummary.innerHTML = `<strong>Transmission &amp; Counting Mode Active:</strong> Live ${esc(SEAT_LABELS[seat])} tallying (${esc(FORM_TYPE_BY_SEAT[seat])}) across Kenya.`;
        }

        updateChatContextLabel();
        await Promise.all([refreshStats(), refreshCounties(), refreshStream(), refreshTalliesQueue()]);
    }

    // ================= TAB NAVIGATION =================
    function setActiveTab(tabId) {
        AppState.activeTab = tabId;
        document.querySelectorAll('.tab-btn').forEach((b) => {
            b.classList.toggle('active', b.getAttribute('data-tab') === tabId);
        });
        document.querySelectorAll('.tab-pane').forEach((p) => {
            p.classList.toggle('active', p.id === tabId);
        });

        if (tabId === 'tab-map' && Map3D) {
            if (Map3D.viewMode === '3d') Map3D.resize3D();
            else Map3D.invalidate2DSize();
        } else if (tabId === 'tab-stations') {
            refreshStations();
            if (AppState.mode === 'voting') refreshVotingRecords();
        } else if (tabId === 'tab-stream') {
            refreshStream();
        } else if (tabId === 'tab-portal') {
            refreshTalliesQueue();
            refreshPortalStationCandidates();
        } else if (tabId === 'tab-audit') {
            refreshAuditLogs();
        }
    }

    // ================= DATA FETCHING: STATS & HERO CARDS =================
    async function refreshStats() {
        try {
            const params = new URLSearchParams({
                mode: AppState.mode,
                seat: AppState.seat
            });
            if (AppState.mode === 'counting') {
                if (AppState.seatCountyId) params.set('county_id', AppState.seatCountyId);
                if (AppState.seatConstituencyId) params.set('constituency_id', AppState.seatConstituencyId);
            }

            const data = await Auth.apiFetch(`/api/stats?${params.toString()}`);
            renderHeroCards(data);
            renderSideAnalytics(data);
            syncSimulationButtons(data.simulation);
        } catch (err) {
            console.warn('Stats refresh error:', err.message);
        }
    }

    function renderHeroCards(data) {
        const isVoting = AppState.mode === 'voting';
        const stations = data.stations || {};
        const turnout = data.turnout || {};
        const leader = data.leader || null;
        const art138 = data.article_138 || null;

        // Update total stations badge
        const totalStns = Number(stations.total || 0);
        const bannerBadge = document.getElementById('banner-stations-badge');
        if (bannerBadge && totalStns > 0) {
            bannerBadge.textContent = `${totalStns.toLocaleString()} STATIONS`;
        }

        // 1. Race Leader Card (Image & Party)
        const leaderTitle = document.getElementById('hero-leader-title');
        const leaderAvatar = document.getElementById('hero-leader-avatar');
        const leaderName = document.getElementById('hero-leader-name');
        const leaderParty = document.getElementById('hero-leader-party');
        const leaderPct = document.getElementById('hero-leader-pct');
        const leaderProg = document.getElementById('hero-leader-progress');
        const leaderVotes = document.getElementById('hero-leader-votes');
        const thresholdBadge = document.getElementById('hero-threshold-badge');

        if (leaderTitle) {
            leaderTitle.textContent = isVoting
                ? 'Presidential Race Leader'
                : `${SEAT_LABELS[AppState.seat] || 'Race'} Leader`;
        }

        if (leader) {
            if (leaderAvatar) leaderAvatar.src = resolveCandidateAvatar(leader, isVoting ? 'presidential' : AppState.seat);
            if (leaderName) leaderName.textContent = leader.name || 'Awaiting Results';
            if (leaderParty) {
                leaderParty.textContent = leader.party || '-';
                leaderParty.className = `party-chip ${partyChipClass(leader.party)}`;
            }
            const pct = Number(leader.percentage || 0);
            if (leaderPct) leaderPct.textContent = `${pct.toFixed(1)}%`;
            if (leaderProg) {
                leaderProg.style.width = `${Math.min(100, Math.max(0, pct))}%`;
                if (leader.party_color) leaderProg.style.background = leader.party_color;
            }
            if (leaderVotes) leaderVotes.textContent = `${Number(leader.votes || 0).toLocaleString()} votes`;
        }

        if (thresholdBadge) {
            if (art138 && (AppState.seat === 'presidential' || isVoting)) {
                const met = Boolean(art138.met_threshold);
                const c25 = Number(art138.counties_over_25_pct || 0);
                thresholdBadge.textContent = met
                    ? `✓ Art. 138 Met (${c25}/47 Counties ≥25%)`
                    : `Art. 138: ${c25}/24 Counties ≥25%`;
                thresholdBadge.style.color = met ? '#34d399' : '#fbbf24';
            } else {
                thresholdBadge.textContent = FORM_TYPE_BY_SEAT[AppState.seat] || 'Live Tally';
                thresholdBadge.style.color = '#93c5fd';
            }
        }

        // 2. Stations Card
        const stTitle = document.getElementById('hero-stations-title');
        const stPrimary = document.getElementById('hero-stations-primary');
        const stTotal = document.getElementById('hero-stations-total');
        const stProg = document.getElementById('hero-stations-progress');
        const stSubLeft = document.getElementById('hero-stations-sub-left');
        const stSubRight = document.getElementById('hero-stations-sub-right');

        if (stTotal) stTotal.textContent = `/ ${totalStns.toLocaleString()}`;
        if (isVoting) {
            const opened = Number(stations.opened || 0);
            const closed = Number(stations.closed || 0);
            const pending = Number(stations.pending || Math.max(0, totalStns - opened - closed));
            const pct = totalStns > 0 ? ((opened + closed) / totalStns) * 100 : 0;
            if (stTitle) stTitle.textContent = 'Stations Opened / Closed';
            if (stPrimary) stPrimary.textContent = opened.toLocaleString();
            if (stProg) stProg.style.width = `${Math.min(100, pct)}%`;
            if (stSubLeft) stSubLeft.textContent = `${closed.toLocaleString()} closed • ${pending.toLocaleString()} pending`;
            if (stSubRight) stSubRight.textContent = `${pct.toFixed(1)}% active`;
        } else {
            const transmitted = Number(stations.transmitted || 0);
            const verified = Number(stations.verified || 0);
            const pct = Number(stations.transmitted_pct || (totalStns > 0 ? (transmitted / totalStns) * 100 : 0));
            if (stTitle) stTitle.textContent = 'Stations Transmitted / Verified';
            if (stPrimary) stPrimary.textContent = transmitted.toLocaleString();
            if (stProg) stProg.style.width = `${Math.min(100, pct)}%`;
            if (stSubLeft) stSubLeft.textContent = `${verified.toLocaleString()} verified • ${Math.max(0, totalStns - transmitted).toLocaleString()} remaining`;
            if (stSubRight) stSubRight.textContent = `${pct.toFixed(2)}% transmitted`;
        }

        // 3. Total Ballots Cast & % of 27M Registered
        const ballots = Number(isVoting ? (turnout.total_ballots_cast || 0) : (turnout.total_votes_cast ?? turnout.total_ballots_cast ?? 0));
        const pct27m = Number(turnout.pct_of_27m || (ballots / 27000000) * 100);
        const regScope = Number(turnout.registered_voters || 27000000);
        const ballotsEl = document.getElementById('hero-ballots-total');
        const turnoutProg = document.getElementById('hero-turnout-progress');
        const turnoutPctEl = document.getElementById('hero-turnout-pct');
        const regLbl = document.getElementById('hero-registered-label');

        if (ballotsEl) ballotsEl.textContent = ballots.toLocaleString();
        if (turnoutProg) turnoutProg.style.width = `${Math.min(100, Number(turnout.turnout_pct || pct27m))}%`;
        if (turnoutPctEl) turnoutPctEl.textContent = `${pct27m.toFixed(2)}% of 27M Registered`;
        if (regLbl) regLbl.textContent = `${regScope.toLocaleString()} Scope Reg.`;

        // 4. Fourth Card: Biometric vs Manual (Voting) OR Valid vs Rejected & Verified Forms (Counting)
        const fTitle = document.getElementById('hero-fourth-title');
        const fVal = document.getElementById('hero-fourth-value');
        const fBioBar = document.getElementById('hero-bio-bar');
        const fManBar = document.getElementById('hero-manual-bar');
        const fLeft = document.getElementById('hero-fourth-left');
        const fRight = document.getElementById('hero-fourth-right');

        if (isVoting) {
            const bio = Number(turnout.biometric_identified || 0);
            const man = Number(turnout.manual_identified || 0);
            const bioPct = Number(turnout.biometric_pct || 0);
            const manPct = Number(turnout.manual_pct || 0);
            if (fTitle) fTitle.textContent = 'Biometric (KIEMS) vs Manual ID';
            if (fVal) fVal.innerHTML = `${bioPct.toFixed(1)}% <span style="font-size:0.86rem;color:var(--text-muted);font-weight:600;">KIEMS</span>`;
            if (fBioBar) fBioBar.style.width = `${Math.min(100, bioPct)}%`;
            if (fManBar) fManBar.style.width = `${Math.min(100, manPct)}%`;
            if (fLeft) fLeft.textContent = `Biometric: ${bio.toLocaleString()}`;
            if (fRight) fRight.textContent = `Manual: ${man.toLocaleString()}`;

            // Side panel KIEMS summary
            const sbCount = document.getElementById('side-bio-count');
            const smCount = document.getElementById('side-manual-count');
            const sbRatio = document.getElementById('side-bio-ratio');
            if (sbCount) sbCount.textContent = bio.toLocaleString();
            if (smCount) smCount.textContent = man.toLocaleString();
            if (sbRatio) sbRatio.textContent = `${bioPct.toFixed(1)}% Biometric • ${manPct.toFixed(1)}% Manual`;
        } else {
            const valid = Number(turnout.valid_votes || 0);
            const rej = Number(turnout.rejected_votes || 0);
            const tot = valid + rej;
            const validPct = tot > 0 ? (valid / tot) * 100 : 0;
            const rejPct = tot > 0 ? (rej / tot) * 100 : 0;
            if (fTitle) fTitle.textContent = `${FORM_TYPE_BY_SEAT[AppState.seat] || 'Form'} Valid vs Rejected`;
            if (fVal) fVal.innerHTML = `${valid.toLocaleString()} <span style="font-size:0.86rem;color:var(--text-muted);font-weight:600;">valid</span>`;
            if (fBioBar) fBioBar.style.width = `${Math.min(100, validPct)}%`;
            if (fManBar) fManBar.style.width = `${Math.min(100, rejPct)}%`;
            if (fLeft) fLeft.textContent = `Valid: ${validPct.toFixed(1)}%`;
            if (fRight) fRight.textContent = `Rejected: ${rej.toLocaleString()}`;
        }
    }

    function renderSideAnalytics(data) {
        // Update Hourly Turnout Chart (Voting Mode)
        const series = Array.isArray(data.hourly_series) ? data.hourly_series : [];
        if (AppState.hourlyChart && series.length) {
            AppState.hourlyChart.data.labels = series.map((pt) => pt.label || `${String(pt.hour_slot).padStart(2, '0')}:00`);
            AppState.hourlyChart.data.datasets[0].data = series.map((pt) => Number(pt.biometric || 0));
            AppState.hourlyChart.data.datasets[1].data = series.map((pt) => Number(pt.manual || 0));
            AppState.hourlyChart.update('none');
        }

        // Update Counting Mode Chart & Candidate Profile Cards
        const cands = Array.isArray(data.candidates) ? data.candidates : [];
        const chartTitle = document.getElementById('counting-chart-title');
        if (chartTitle) {
            const scopeName = data.scope?.constituency_name || data.scope?.county_name || 'National';
            chartTitle.textContent = `${SEAT_LABELS[AppState.seat] || 'Race'} (${scopeName})`;
        }

        if (AppState.seatChart && cands.length) {
            AppState.seatChart.data.labels = cands.map((c) => c.name || c.party);
            AppState.seatChart.data.datasets[0].data = cands.map((c) => Number(c.votes || 0));
            AppState.seatChart.data.datasets[0].backgroundColor = cands.map((c) => c.party_color || '#64748b');
            AppState.seatChart.update('none');
        }

        const listEl = document.getElementById('candidates-list');
        if (listEl) {
            if (!cands.length) {
                listEl.innerHTML = '<div style="font-size:0.82rem;color:var(--text-muted);">Select a county/constituency or await candidate tally data.</div>';
            } else {
                listEl.innerHTML = cands.map((c) => {
                    const avatar = resolveCandidateAvatar(c, AppState.seat);
                    const pct = Number(c.percentage || 0).toFixed(1);
                    const col = safeHexColor(c.party_color, '#64748b');
                    return `
                        <div class="candidate-card">
                            <img class="candidate-card-avatar" src="${esc(avatar)}" alt="${esc(c.name)}" style="border-color:${esc(col)};" />
                            <div class="candidate-card-body">
                                <div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;">
                                    <div style="font-weight:800;font-size:0.9rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(c.name)}</div>
                                    <div style="font-weight:800;font-size:0.95rem;color:${esc(col)};">${pct}%</div>
                                </div>
                                <div style="display:flex;justify-content:space-between;align-items:center;margin-top:2px;font-size:0.74rem;color:var(--text-muted);">
                                    <span><span class="party-chip ${partyChipClass(c.party)}" style="font-size:0.64rem;padding:0.08rem 0.38rem;">${esc(c.party)}</span> ${c.incumbent ? '• Incumbent' : ''}</span>
                                    <span>${Number(c.votes || 0).toLocaleString()} votes</span>
                                </div>
                                <div class="progress-slim" style="height:4px;margin-top:5px;">
                                    <div class="progress-slim-fill" style="width:${Math.min(100, Number(c.percentage || 0))}%;background:${esc(col)};"></div>
                                </div>
                            </div>
                        </div>
                    `;
                }).join('');
            }
        }

        // Article 138 box visibility (Presidential only)
        const artBox = document.getElementById('article-138-box');
        const artStatus = document.getElementById('article-138-status');
        if (artBox) artBox.style.display = AppState.seat === 'presidential' ? 'block' : 'none';
        if (artStatus && data.article_138) {
            const a = data.article_138;
            artStatus.innerHTML = `
                Leader share: <strong>${Number(a.leader_percentage || 0).toFixed(2)}%</strong> (requires &gt;50%+1) •
                Counties ≥25%: <strong>${Number(a.counties_over_25_pct || 0)} / 47</strong> (requires ≥24) •
                Status: <strong style="color:${a.met_threshold ? '#34d399' : '#fbbf24'};">${a.met_threshold ? 'CONSTITUTIONAL THRESHOLD MET' : 'PENDING / IN PROGRESS'}</strong>
            `;
        }
    }

    // ================= COUNTIES & CONSTITUENCIES =================
    async function refreshCounties() {
        try {
            const params = new URLSearchParams({
                mode: AppState.mode,
                seat: AppState.seat
            });
            const data = await Auth.apiFetch(`/api/counties?${params.toString()}`);
            const counties = Array.isArray(data) ? data : (data.counties || []);
            AppState.counties = counties;

            populateCountySelects(counties);
            if (Map3D) {
                Map3D.updateData(counties, AppState.mode, AppState.seat);
            }
        } catch (err) {
            console.warn('Counties refresh error:', err.message);
        }
    }

    function populateCountySelects(counties) {
        const ids = ['map-county-jump', 'station-county-filter', 'seat-county-select'];
        ids.forEach((id) => {
            const sel = document.getElementById(id);
            if (!sel || sel.options.length > 1) return;
            counties.forEach((c) => {
                const opt = document.createElement('option');
                opt.value = String(c.id);
                opt.textContent = `${c.code} - ${c.name} (${Number(c.total_stations || 0).toLocaleString()} stns)`;
                sel.appendChild(opt);
            });
        });
    }

    async function populateConstituencyDropdown(selectId, countyId, selectFirst = false) {
        const sel = document.getElementById(selectId);
        if (!sel) return;
        try {
            const qs = countyId ? `?county_id=${encodeURIComponent(countyId)}` : '';
            const data = await Auth.apiFetch(`/api/constituencies${qs}`);
            const list = Array.isArray(data) ? data : (data.constituencies || []);
            const prevVal = sel.value;

            sel.innerHTML = '';
            if (!selectFirst) {
                const allOpt = document.createElement('option');
                allOpt.value = '';
                allOpt.textContent = countyId ? `All Constituencies (${list.length})` : 'All 290 Constituencies';
                sel.appendChild(allOpt);
            }
            list.forEach((con) => {
                const opt = document.createElement('option');
                opt.value = String(con.id);
                opt.textContent = `${con.code} - ${con.name}`;
                sel.appendChild(opt);
            });

            if (prevVal && list.some((x) => String(x.id) === String(prevVal))) {
                sel.value = prevVal;
            } else if (selectFirst && list.length > 0) {
                sel.value = String(list[0].id);
            }
        } catch (err) {
            console.warn('Constituencies fetch error:', err.message);
        }
    }

    // ================= POLLING STATIONS EXPLORER (50,000+ STATIONS) =================
    async function refreshStations() {
        try {
            const params = new URLSearchParams({
                page: String(AppState.stationsPage),
                limit: String(AppState.stationsLimit)
            });
            const countyId = document.getElementById('station-county-filter')?.value || '';
            const constId = document.getElementById('station-constituency-filter')?.value || '';
            const status = document.getElementById('station-status-filter')?.value || '';
            const search = (document.getElementById('station-search')?.value || '').trim();

            if (countyId) params.set('county_id', countyId);
            if (constId) params.set('constituency_id', constId);
            if (status) params.set('status', status);
            if (search) params.set('search', search);

            const data = await Auth.apiFetch(`/api/stations?${params.toString()}`);
            const items = data.items || [];
            AppState.stationsCache = items;
            AppState.stationsTotalPages = Number(data.pages || 1);

            items.forEach((st) => {
                AppState.stationLookup[String(st.id)] = st;
            });

            renderStationsTable(data);
            populateStationSelectors(items);
        } catch (err) {
            console.warn('Stations fetch error:', err.message);
        }
    }

    function populateStationSelectors(stations) {
        const selects = ['vr-station-select', 'tally-station-select'];
        selects.forEach((id) => {
            const sel = document.getElementById(id);
            if (!sel) return;
            const currentVal = sel.value;
            // Rebuild options cleanly when empty or searching
            if (sel.options.length <= 1 || id === 'tally-station-select') {
                sel.innerHTML = '<option value="">Select a polling station...</option>';
                stations.forEach((st) => {
                    const opt = document.createElement('option');
                    opt.value = String(st.id);
                    opt.dataset.registered = String(st.registered_voters || 700);
                    opt.textContent = `${st.station_code} — ${st.name} (${st.county_name || ''}, Reg: ${st.registered_voters})`;
                    sel.appendChild(opt);
                });
                if (currentVal && stations.some((s) => String(s.id) === String(currentVal))) {
                    sel.value = currentVal;
                }
            }
        });
    }

    function renderStationsTable(data) {
        const tbody = document.getElementById('stations-table-body');
        const pageInfo = document.getElementById('pagination-info');
        const btnPrev = document.getElementById('btn-prev-page');
        const btnNext = document.getElementById('btn-next-page');
        if (!tbody) return;

        const items = data.items || [];
        const total = Number(data.total || 0);

        if (!items.length) {
            tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--text-muted);padding:2rem;">No polling stations match the current filter.</td></tr>';
            if (pageInfo) pageInfo.textContent = '0 stations found';
            return;
        }

        const canPostVoting = Auth.hasPermission('voting_record_post');
        const canPostTally = Auth.hasPermission('votes_count_post');

        tbody.innerHTML = items.map((s) => {
            const stStatus = String(s.status || 'pending').toLowerCase();
            const statusClass = stStatus === 'verified' ? 'status-verified' : (stStatus === 'uploaded' ? 'status-uploaded' : 'status-pending');
            const voteBadge = s.closed_at
                ? '<span class="status-pill status-closed">CLOSED</span>'
                : (s.is_open ? '<span class="status-pill status-open">OPEN</span>' : '<span class="status-pill status-pending">PENDING</span>');
            const coords = (Number.isFinite(Number(s.lat)) && Number.isFinite(Number(s.lng)))
                ? `${Number(s.lat).toFixed(4)}, ${Number(s.lng).toFixed(4)}`
                : '-';

            return `
                <tr>
                    <td><span style="font-family:monospace;font-weight:700;color:var(--gold);">${esc(s.station_code)}</span></td>
                    <td style="font-weight:600;">${esc(s.name)}</td>
                    <td style="font-size:0.8rem;color:var(--text-muted);">${esc(s.county_name || '-')} / ${esc(s.constituency_name || '-')}</td>
                    <td style="font-family:monospace;font-size:0.75rem;color:var(--text-muted);">${esc(coords)}</td>
                    <td><strong>${Number(s.registered_voters || 0).toLocaleString()}</strong> <span style="font-size:0.7rem;color:var(--text-muted);">/ 700</span></td>
                    <td>${voteBadge}</td>
                    <td><span class="status-pill ${statusClass}">${esc(stStatus.toUpperCase())}</span></td>
                    <td>
                        <div style="display:flex;gap:0.3rem;flex-wrap:wrap;">
                            <button type="button" class="sim-btn" style="padding:0.25rem 0.5rem;font-size:0.74rem;" data-inspect-station="${esc(s.id)}">
                                <i class="fa fa-eye"></i> Inspect
                            </button>
                            ${canPostVoting ? `<button type="button" class="sim-btn" style="padding:0.25rem 0.5rem;font-size:0.74rem;color:#34d399;" data-quick-vote-station="${esc(s.id)}"><i class="fa fa-fingerprint"></i> +Vote</button>` : ''}
                            ${canPostTally ? `<button type="button" class="sim-btn" style="padding:0.25rem 0.5rem;font-size:0.74rem;color:var(--gold);" data-quick-tally-station="${esc(s.id)}"><i class="fa fa-calculator"></i> +Tally</button>` : ''}
                        </div>
                    </td>
                </tr>
            `;
        }).join('');

        // Bind row action listeners cleanly (zero inline onclick XSS)
        tbody.querySelectorAll('[data-inspect-station]').forEach((btn) => {
            btn.addEventListener('click', () => openStationInspector(Number(btn.getAttribute('data-inspect-station'))));
        });
        tbody.querySelectorAll('[data-quick-vote-station]').forEach((btn) => {
            btn.addEventListener('click', () => openVotingRecordModal(null, Number(btn.getAttribute('data-quick-vote-station'))));
        });
        tbody.querySelectorAll('[data-quick-tally-station]').forEach((btn) => {
            btn.addEventListener('click', () => jumpToStationTallyPortal(Number(btn.getAttribute('data-quick-tally-station'))));
        });

        const start = ((Number(data.page || 1) - 1) * Number(data.limit || 15)) + 1;
        const end = Math.min(start + items.length - 1, total);
        if (pageInfo) {
            pageInfo.textContent = `Showing ${start.toLocaleString()}–${end.toLocaleString()} of ${total.toLocaleString()} real polling stations (Page ${data.page} / ${AppState.stationsTotalPages})`;
        }
        if (btnPrev) btnPrev.disabled = AppState.stationsPage <= 1;
        if (btnNext) btnNext.disabled = AppState.stationsPage >= AppState.stationsTotalPages;
    }

    // ================= STATION INSPECTOR MODAL =================
    async function openStationInspector(stationId) {
        openModal('station-inspect-modal');
        const titleEl = document.getElementById('inspect-modal-title');
        const bodyEl = document.getElementById('inspect-modal-body');
        if (titleEl) titleEl.textContent = 'Loading Polling Station...';
        if (bodyEl) bodyEl.innerHTML = '<div style="padding:1.5rem;text-align:center;color:var(--text-muted);"><i class="fa fa-spinner fa-spin"></i> Loading station telemetry...</div>';

        try {
            const data = await Auth.apiFetch(`/api/stations/${encodeURIComponent(stationId)}`);
            const st = data.station || {};
            const vRecords = data.voting_records || [];
            const tallies = data.tallies || [];
            const forms = data.forms || [];

            if (titleEl) titleEl.textContent = `${st.station_code || ''} — ${st.name || 'Station'}`;

            const vRows = vRecords.map((r) => `
                <tr>
                    <td>${String(r.hour_slot).padStart(2, '0')}:00 EAT</td>
                    <td><span class="status-pill ${r.station_status === 'closed' ? 'status-closed' : 'status-open'}">${esc(String(r.station_status || '').toUpperCase())}</span></td>
                    <td style="color:#34d399;">${Number(r.biometric_identified || 0)}</td>
                    <td style="color:#fbbf24;">${Number(r.manual_identified || 0)}</td>
                    <td><strong>${Number(r.total_voted || 0)}</strong></td>
                </tr>
            `).join('');

            const tRows = tallies.map((t) => `
                <tr>
                    <td><strong>${esc(SEAT_LABELS[t.seat_type] || t.seat_type)}</strong> (${esc(t.form_type || FORM_TYPE_BY_SEAT[t.seat_type] || '')})</td>
                    <td>${Number(t.total_votes_cast || 0)} (Rej: ${Number(t.rejected_votes || 0)})</td>
                    <td><span class="status-pill ${t.is_transmitted ? 'status-verified' : 'status-draft'}">${t.is_transmitted ? 'TRANSMITTED' : 'DRAFT'}</span></td>
                    <td style="font-family:monospace;font-size:0.72rem;">${esc((t.digital_signature || 'Pending').slice(0, 18))}</td>
                </tr>
            `).join('');

            const fItems = forms.map((f) => `
                <div style="display:flex;justify-content:space-between;align-items:center;padding:0.45rem 0.7rem;background:rgba(255,255,255,0.03);border:1px solid var(--border-glass);border-radius:8px;margin-bottom:0.4rem;">
                    <span><i class="fa fa-file-image" style="color:var(--gold);"></i> <strong>${esc(f.original_filename)}</strong> (${esc(f.seat_type)})</span>
                    <a href="${esc(safeUrl(f.url || `/api/forms/${f.id}`, '#'))}" target="_blank" rel="noopener noreferrer" class="sim-btn" style="text-decoration:none;font-size:0.74rem;">
                        <i class="fa fa-external-link-alt"></i> View
                    </a>
                </div>
            `).join('');

            if (bodyEl) {
                bodyEl.innerHTML = `
                    <div style="display:grid;grid-template-columns:repeat(2,1fr);gap:0.65rem;background:rgba(255,255,255,0.03);border:1px solid var(--border-glass);border-radius:10px;padding:0.9rem;margin-bottom:1rem;">
                        <div><strong>County:</strong> ${esc(st.county_name || '-')}</div>
                        <div><strong>Constituency:</strong> ${esc(st.constituency_name || '-')}</div>
                        <div><strong>Ward:</strong> ${esc(st.ward_name || '-')}</div>
                        <div><strong>Registered Voters:</strong> <span style="color:var(--gold);font-weight:800;">${Number(st.registered_voters || 0)}</span> / 700 cap</div>
                        <div><strong>Geolocation:</strong> <span style="font-family:monospace;">${Number(st.lat || 0).toFixed(5)}, ${Number(st.lng || 0).toFixed(5)}</span></div>
                        <div><strong>Status:</strong> <span class="status-pill status-uploaded">${esc(String(st.status || 'pending').toUpperCase())}</span></div>
                    </div>

                    <div style="margin-bottom:1rem;">
                        <strong style="font-size:0.82rem;color:var(--emerald);">Hourly Voting Records (${vRecords.length})</strong>
                        <div class="table-responsive" style="margin-top:0.4rem;">
                            <table>
                                <thead><tr><th>Hour</th><th>Status</th><th>Biometric</th><th>Manual</th><th>Total</th></tr></thead>
                                <tbody>${vRows || '<tr><td colspan="5" style="color:var(--text-muted);text-align:center;">No hourly records logged yet.</td></tr>'}</tbody>
                            </table>
                        </div>
                    </div>

                    <div style="margin-bottom:1rem;">
                        <strong style="font-size:0.82rem;color:var(--gold);">Seat Tallies (${tallies.length})</strong>
                        <div class="table-responsive" style="margin-top:0.4rem;">
                            <table>
                                <thead><tr><th>Seat / Form</th><th>Cast</th><th>Transmission</th><th>Signature</th></tr></thead>
                                <tbody>${tRows || '<tr><td colspan="4" style="color:var(--text-muted);text-align:center;">No tallies recorded yet.</td></tr>'}</tbody>
                            </table>
                        </div>
                    </div>

                    <div>
                        <strong style="font-size:0.82rem;color:#93c5fd;">Uploaded Statutory Forms (${forms.length})</strong>
                        <div style="margin-top:0.4rem;">${fItems || '<div style="color:var(--text-muted);font-size:0.8rem;">No statutory form images uploaded yet.</div>'}</div>
                    </div>
                `;
            }
        } catch (err) {
            if (bodyEl) bodyEl.innerHTML = `<div style="color:#f87171;">${esc(err.message)}</div>`;
        }
    }

    // ================= VOTING RECORDS CRUD (HOURLY INCREMENTS) =================
    async function refreshVotingRecords() {
        try {
            const params = new URLSearchParams({ page: '1', limit: '25' });
            const hour = document.getElementById('voting-hour-filter')?.value || '';
            if (hour) params.set('hour_slot', hour);

            const data = await Auth.apiFetch(`/api/voting/records?${params.toString()}`);
            const items = data.items || [];
            renderVotingRecordsTable(items);
            renderMiniVotingRecords(items.slice(0, 6));
        } catch (err) {
            console.warn('Voting records refresh error:', err.message);
        }
    }

    function renderMiniVotingRecords(items) {
        const box = document.getElementById('recent-voting-records-mini');
        if (!box) return;
        if (!items.length) {
            box.innerHTML = '<div style="font-size:0.78rem;color:var(--text-muted);">No hourly records submitted yet. Trigger simulation or log an hour.</div>';
            return;
        }
        box.innerHTML = items.map((r) => `
            <div style="display:flex;justify-content:space-between;align-items:center;padding:0.45rem 0.65rem;background:rgba(255,255,255,0.025);border:1px solid var(--border-glass);border-radius:8px;font-size:0.76rem;">
                <div>
                    <strong style="color:var(--gold);">${String(r.hour_slot).padStart(2, '0')}:00</strong> • ${esc(r.station_name || r.station_code || `Station #${r.station_id}`)}
                </div>
                <div>
                    <span style="color:#34d399;">${Number(r.biometric_identified || 0)}B</span> /
                    <span style="color:#fbbf24;">${Number(r.manual_identified || 0)}M</span>
                </div>
            </div>
        `).join('');
    }

    function renderVotingRecordsTable(items) {
        const tbody = document.getElementById('voting-records-tbody');
        if (!tbody) return;
        if (!items.length) {
            tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--text-muted);padding:1.5rem;">No hourly voting records recorded yet.</td></tr>';
            return;
        }

        const canPut = Auth.hasPermission('voting_record_put');
        const canDel = Auth.hasPermission('voting_record_delete');

        tbody.innerHTML = items.map((r) => `
            <tr>
                <td><strong style="color:var(--gold);">${String(r.hour_slot).padStart(2, '0')}:00 EAT</strong></td>
                <td>
                    <div style="font-weight:700;">${esc(r.station_name || `Station #${r.station_id}`)}</div>
                    <div style="font-size:0.72rem;color:var(--text-muted);font-family:monospace;">${esc(r.station_code || '')}</div>
                </td>
                <td><span class="status-pill ${r.station_status === 'closed' ? 'status-closed' : 'status-open'}">${esc(String(r.station_status || 'open').toUpperCase())}</span></td>
                <td style="color:#34d399;font-weight:700;">${Number(r.biometric_identified || 0).toLocaleString()}</td>
                <td style="color:#fbbf24;font-weight:700;">${Number(r.manual_identified || 0).toLocaleString()}</td>
                <td><strong>${Number(r.total_voted || 0).toLocaleString()}</strong></td>
                <td style="font-size:0.76rem;color:var(--text-muted);">${r.created_at ? esc(new Date(r.created_at).toLocaleTimeString()) : '-'}</td>
                <td>
                    <div style="display:flex;gap:0.35rem;">
                        ${canPut ? `<button type="button" class="sim-btn" style="padding:0.24rem 0.5rem;font-size:0.72rem;" data-edit-vr="${esc(r.id)}"><i class="fa fa-pen"></i> Edit</button>` : ''}
                        ${canDel ? `<button type="button" class="btn-danger" style="padding:0.24rem 0.5rem;font-size:0.72rem;" data-del-vr="${esc(r.id)}"><i class="fa fa-trash"></i></button>` : ''}
                        ${!canPut && !canDel ? '<span style="font-size:0.72rem;color:var(--text-dim);">Read-only</span>' : ''}
                    </div>
                </td>
            </tr>
        `).join('');

        tbody.querySelectorAll('[data-edit-vr]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const id = Number(btn.getAttribute('data-edit-vr'));
                const rec = items.find((x) => Number(x.id) === id);
                if (rec) openVotingRecordModal(rec, rec.station_id);
            });
        });

        tbody.querySelectorAll('[data-del-vr]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const id = Number(btn.getAttribute('data-del-vr'));
                if (!confirm(`Delete voting record #${id}? This action is logged in the immutable audit trail.`)) return;
                try {
                    await Auth.apiFetch(`/api/voting/records/${encodeURIComponent(id)}`, { method: 'DELETE' });
                    showToast(`Voting record #${id} deleted.`);
                    await Promise.all([refreshVotingRecords(), refreshStats(), refreshCounties()]);
                } catch (err) {
                    showToast(err.message, true);
                }
            });
        });
    }

    function openVotingRecordModal(existingRecord = null, prefillStationId = null) {
        const titleEl = document.getElementById('voting-modal-title');
        const editIdEl = document.getElementById('vr-edit-id');
        const stationSel = document.getElementById('vr-station-select');
        const hourSel = document.getElementById('vr-hour-slot');
        const statusSel = document.getElementById('vr-station-status');
        const bioInput = document.getElementById('vr-biometric');
        const manInput = document.getElementById('vr-manual');

        // Ensure dropdown has stations (prefer user's assigned station if PA)
        if (stationSel && prefillStationId && !Array.from(stationSel.options).some((o) => String(o.value) === String(prefillStationId))) {
            const cached = AppState.stationLookup[String(prefillStationId)];
            const opt = document.createElement('option');
            opt.value = String(prefillStationId);
            opt.dataset.registered = String(cached?.registered_voters || 700);
            opt.textContent = cached ? `${cached.station_code} — ${cached.name} (Reg: ${cached.registered_voters})` : `Station #${prefillStationId}`;
            stationSel.appendChild(opt);
        }

        if (existingRecord) {
            if (titleEl) titleEl.innerHTML = '<i class="fa fa-pen" style="color:var(--gold);"></i> Edit Hourly Voting Record';
            if (editIdEl) editIdEl.value = String(existingRecord.id);
            if (stationSel) {
                stationSel.value = String(existingRecord.station_id);
                stationSel.disabled = true;
            }
            if (hourSel) hourSel.value = String(existingRecord.hour_slot);
            if (statusSel) statusSel.value = existingRecord.station_status || 'open';
            if (bioInput) bioInput.value = String(existingRecord.biometric_identified || 0);
            if (manInput) manInput.value = String(existingRecord.manual_identified || 0);
        } else {
            if (titleEl) titleEl.innerHTML = '<i class="fa fa-fingerprint" style="color:var(--emerald);"></i> Submit Hourly Voting Record';
            if (editIdEl) editIdEl.value = '';
            if (stationSel) {
                stationSel.disabled = false;
                const defaultStn = prefillStationId || Auth.AuthState.user?.station_id || '';
                if (defaultStn) stationSel.value = String(defaultStn);
            }
            if (hourSel) hourSel.value = '10';
            if (statusSel) statusSel.value = 'open';
            if (bioInput) bioInput.value = '0';
            if (manInput) manInput.value = '0';
        }

        updateVotingRecordCapMeter();
        openModal('voting-record-modal');
    }

    function updateVotingRecordCapMeter() {
        const stationSel = document.getElementById('vr-station-select');
        const bio = Math.max(0, Number(document.getElementById('vr-biometric')?.value || 0));
        const man = Math.max(0, Number(document.getElementById('vr-manual')?.value || 0));
        const total = bio + man;

        const selectedOpt = stationSel?.options[stationSel.selectedIndex];
        const maxAllowed = Math.min(700, Number(selectedOpt?.dataset?.registered || 700));

        const totalEl = document.getElementById('vr-total-display');
        const maxEl = document.getElementById('vr-max-display');
        const meter = document.getElementById('vr-cap-meter');
        const submitBtn = document.getElementById('btn-vr-submit');

        if (totalEl) totalEl.textContent = String(total);
        if (maxEl) maxEl.textContent = String(maxAllowed);
        const exceeded = total > maxAllowed || total > 700;
        if (meter) meter.classList.toggle('cap-exceeded', exceeded);
        if (submitBtn) submitBtn.disabled = exceeded;
    }

    async function handleVotingRecordSubmit(e) {
        e.preventDefault();
        const editId = document.getElementById('vr-edit-id')?.value || '';
        const stationId = Number(document.getElementById('vr-station-select')?.value || 0);
        const hourSlot = Number(document.getElementById('vr-hour-slot')?.value || 6);
        const stationStatus = document.getElementById('vr-station-status')?.value || 'open';
        const biometric = Number(document.getElementById('vr-biometric')?.value || 0);
        const manual = Number(document.getElementById('vr-manual')?.value || 0);

        if (!stationId) {
            showToast('Please select a polling station.', true);
            return;
        }
        if (biometric + manual > 700) {
            showToast('Total voters cannot exceed the IEBC 700 voters/station hard cap.', true);
            return;
        }

        try {
            if (editId) {
                await Auth.apiFetch(`/api/voting/records/${encodeURIComponent(editId)}`, {
                    method: 'PUT',
                    body: JSON.stringify({
                        hour_slot: hourSlot,
                        biometric_identified: biometric,
                        manual_identified: manual,
                        station_status: stationStatus
                    })
                });
                showToast(`Updated voting record #${editId}.`);
            } else {
                await Auth.apiFetch('/api/voting/records', {
                    method: 'POST',
                    body: JSON.stringify({
                        station_id: stationId,
                        hour_slot: hourSlot,
                        biometric_identified: biometric,
                        manual_identified: manual,
                        station_status: stationStatus
                    })
                });
                showToast('Hourly voting record submitted & logged.');
            }
            closeModal('voting-record-modal');
            await Promise.all([refreshVotingRecords(), refreshStats(), refreshCounties(), refreshStations()]);
        } catch (err) {
            showToast(err.message, true);
        }
    }

    // ================= COUNTING MODE: STREAM, TALLIES & STATUTORY FORMS =================
    async function refreshStream() {
        try {
            const data = await Auth.apiFetch(`/api/results/recent?seat=${encodeURIComponent(AppState.seat)}&limit=25`);
            const items = data.items || [];
            const tbody = document.getElementById('stream-table-body');
            const titleEl = document.getElementById('stream-panel-title');
            if (titleEl) {
                titleEl.textContent = `Live Transmitted Tallies — ${SEAT_LABELS[AppState.seat]} (${FORM_TYPE_BY_SEAT[AppState.seat]})`;
            }
            if (!tbody) return;
            if (!items.length) {
                tbody.innerHTML = '<tr><td colspan="9" style="text-align:center;color:var(--text-muted);padding:2rem;">No transmitted tallies for this seat yet. Trigger simulation or transmit from Portal.</td></tr>';
                return;
            }
            tbody.innerHTML = items.map((item) => `
                <tr>
                    <td style="font-size:0.78rem;color:var(--text-muted);">${item.transmitted_at ? esc(new Date(item.transmitted_at).toLocaleTimeString()) : '-'}</td>
                    <td><span style="font-family:monospace;color:var(--gold);font-weight:700;">${esc(item.station_code || `STN-${item.station_id}`)}</span></td>
                    <td style="font-weight:600;">${esc(item.station_name || '-')}</td>
                    <td>${esc(item.county_name || '-')}</td>
                    <td><span class="status-pill status-uploaded">${esc(item.form_type || FORM_TYPE_BY_SEAT[AppState.seat])}</span></td>
                    <td><strong>${Number(item.total_votes_cast || 0).toLocaleString()}</strong></td>
                    <td>${esc(item.leader_name || '-')} <span style="font-size:0.72rem;color:var(--text-muted);">(${esc(item.leader_party || '-')})</span></td>
                    <td style="font-family:monospace;font-size:0.72rem;color:#93c5fd;">${esc((item.digital_signature || '').slice(0, 18))}…</td>
                    <td><span class="status-pill status-verified">TRANSMITTED</span></td>
                </tr>
            `).join('');
        } catch (err) {
            console.warn('Stream refresh error:', err.message);
        }
    }

    function jumpToStationTallyPortal(stationId) {
        if (AppState.mode !== 'counting') {
            setAppMode('counting');
        }
        setActiveTab('tab-portal');
        const sel = document.getElementById('tally-station-select');
        if (sel) {
            if (!Array.from(sel.options).some((o) => String(o.value) === String(stationId))) {
                const st = AppState.stationLookup[String(stationId)];
                const opt = document.createElement('option');
                opt.value = String(stationId);
                opt.dataset.registered = String(st?.registered_voters || 700);
                opt.textContent = st ? `${st.station_code} — ${st.name} (Reg: ${st.registered_voters})` : `Station #${stationId}`;
                sel.appendChild(opt);
            }
            sel.value = String(stationId);
            refreshPortalStationCandidates();
        }
    }

    function updatePortalFormLabels() {
        const seat = document.getElementById('tally-seat-select')?.value || AppState.seat;
        const formType = FORM_TYPE_BY_SEAT[seat] || 'Form 34A';
        const pill = document.getElementById('portal-form-type-pill');
        const twinHdr = document.getElementById('twin-form-header');
        if (pill) pill.textContent = formType;
        if (twinHdr) {
            twinHdr.textContent = `${(SEAT_LABELS[seat] || seat).toUpperCase()} ELECTION RESULTS AT POLLING STATION (${formType.toUpperCase()})`;
        }

        const readonlyNotice = document.getElementById('portal-rbac-readonly-notice');
        if (readonlyNotice) {
            readonlyNotice.style.display = Auth.hasPermission('votes_count_post') ? 'none' : 'block';
        }
    }

    async function refreshPortalStationCandidates() {
        updatePortalFormLabels();
        const stationId = document.getElementById('tally-station-select')?.value || '';
        const seat = document.getElementById('tally-seat-select')?.value || AppState.seat;
        const formsBox = document.getElementById('uploaded-forms-list');

        try {
            let cands = [];
            let forms = [];
            if (stationId) {
                const stData = await Auth.apiFetch(`/api/stations/${encodeURIComponent(stationId)}`);
                cands = (stData.candidates_by_seat && stData.candidates_by_seat[seat]) || [];
                forms = (stData.forms || []).filter((f) => f.seat_type === seat);
                const st = stData.station || {};
                const codeEl = document.getElementById('twin-station-code');
                const regEl = document.getElementById('twin-registered');
                if (codeEl) codeEl.textContent = st.station_code || `#${stationId}`;
                if (regEl) regEl.textContent = String(st.registered_voters || 700);
            } else {
                const cData = await Auth.apiFetch(`/api/candidates?seat=${encodeURIComponent(seat)}`);
                cands = cData.candidates || [];
            }

            AppState.portalCandidates = cands;
            const c1 = cands[0] || { name: 'Candidate 1', party: '' };
            const c2 = cands[1] || { name: 'Candidate 2', party: '' };
            const c3 = cands[2] || { name: 'Others', party: 'Others' };

            const l1 = document.getElementById('tally-c1-label');
            const l2 = document.getElementById('tally-c2-label');
            const l3 = document.getElementById('tally-c3-label');
            if (l1) l1.textContent = `${c1.name} (${c1.party || 'C1'})`;
            if (l2) l2.textContent = `${c2.name} (${c2.party || 'C2'})`;
            if (l3) l3.textContent = `${c3.name} (${c3.party || 'Others'})`;

            const tc1 = document.getElementById('twin-c1-name');
            const tc2 = document.getElementById('twin-c2-name');
            const tc3 = document.getElementById('twin-c3-name');
            if (tc1) tc1.textContent = `${c1.name} (${c1.party || ''})`;
            if (tc2) tc2.textContent = `${c2.name} (${c2.party || ''})`;
            if (tc3) tc3.textContent = `${c3.name}`;

            // Render uploaded forms for this station & seat (with Delete button for PA, CPA1)
            if (formsBox) {
                const canDeleteImg = Auth.hasPermission('form_image_delete');
                if (!forms.length) {
                    formsBox.innerHTML = '<div style="font-size:0.76rem;color:var(--text-muted);">No statutory form images uploaded for this station &amp; seat yet.</div>';
                } else {
                    formsBox.innerHTML = forms.map((f) => `
                        <div style="display:flex;justify-content:space-between;align-items:center;padding:0.45rem 0.7rem;background:rgba(255,255,255,0.03);border:1px solid var(--border-glass);border-radius:8px;font-size:0.78rem;">
                            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:65%;">
                                <i class="fa fa-file-image" style="color:var(--gold);"></i> ${esc(f.original_filename)}
                            </span>
                            <div style="display:flex;gap:0.35rem;">
                                <a href="${esc(safeUrl(f.url || `/api/forms/${f.id}`, '#'))}" target="_blank" rel="noopener noreferrer" class="sim-btn" style="text-decoration:none;padding:0.2rem 0.5rem;font-size:0.72rem;">View</a>
                                ${canDeleteImg ? `<button type="button" class="btn-danger" style="padding:0.2rem 0.5rem;font-size:0.72rem;" data-del-form-id="${esc(f.id)}"><i class="fa fa-trash"></i></button>` : ''}
                            </div>
                        </div>
                    `).join('');

                    formsBox.querySelectorAll('[data-del-form-id]').forEach((btn) => {
                        btn.addEventListener('click', async () => {
                            const fid = Number(btn.getAttribute('data-del-form-id'));
                            try {
                                await Auth.apiFetch(`/api/forms/${encodeURIComponent(fid)}`, { method: 'DELETE' });
                                showToast('Statutory form image deleted.');
                                await refreshPortalStationCandidates();
                            } catch (err) {
                                showToast(err.message, true);
                            }
                        });
                    });
                }
            }

            updateTallyCapAndTwin();
        } catch (err) {
            console.warn('Portal candidates fetch warning:', err.message);
        }
    }

    function updateTallyCapAndTwin() {
        const v1 = Math.max(0, Number(document.getElementById('tally-c1-votes')?.value || 0));
        const v2 = Math.max(0, Number(document.getElementById('tally-c2-votes')?.value || 0));
        const v3 = Math.max(0, Number(document.getElementById('tally-c3-votes')?.value || 0));
        const rej = Math.max(0, Number(document.getElementById('tally-rejected-votes')?.value || 0));
        const sum = v1 + v2 + v3 + rej;

        const sel = document.getElementById('tally-station-select');
        const opt = sel?.options[sel.selectedIndex];
        const maxReg = Math.min(700, Number(opt?.dataset?.registered || 700));

        const sumEl = document.getElementById('tally-sum-display');
        const maxEl = document.getElementById('tally-max-display');
        const meter = document.getElementById('tally-cap-meter');
        const saveBtn = document.getElementById('btn-save-tally');

        if (sumEl) sumEl.textContent = String(sum);
        if (maxEl) maxEl.textContent = String(maxReg);
        const exceeded = sum > maxReg || sum > 700;
        if (meter) meter.classList.toggle('cap-exceeded', exceeded);
        if (saveBtn && Auth.hasPermission('votes_count_post')) {
            saveBtn.disabled = exceeded;
        }

        // Sync Digital Twin
        const t1 = document.getElementById('twin-c1-votes');
        const t2 = document.getElementById('twin-c2-votes');
        const t3 = document.getElementById('twin-c3-votes');
        const tr = document.getElementById('twin-rejected');
        const tt = document.getElementById('twin-total-cast');
        if (t1) t1.textContent = String(v1);
        if (t2) t2.textContent = String(v2);
        if (t3) t3.textContent = String(v3);
        if (tr) tr.textContent = String(rej);
        if (tt) tt.textContent = String(sum);
    }

    async function handleTallySubmit(e) {
        e.preventDefault();
        const editId = document.getElementById('tally-edit-id')?.value || '';
        const seat = document.getElementById('tally-seat-select')?.value || AppState.seat;
        const stationId = Number(document.getElementById('tally-station-select')?.value || 0);
        const v1 = Number(document.getElementById('tally-c1-votes')?.value || 0);
        const v2 = Number(document.getElementById('tally-c2-votes')?.value || 0);
        const v3 = Number(document.getElementById('tally-c3-votes')?.value || 0);
        const rej = Number(document.getElementById('tally-rejected-votes')?.value || 0);

        if (!stationId) {
            showToast('Select a polling station first.', true);
            return;
        }
        if (v1 + v2 + v3 + rej > 700) {
            showToast('Total votes cast cannot exceed 700 voters/station cap.', true);
            return;
        }

        const cands = AppState.portalCandidates || [];
        const payload = {
            station_id: stationId,
            seat_type: seat,
            candidate_1_id: cands[0]?.id || undefined,
            candidate_1_votes: v1,
            candidate_2_id: cands[1]?.id || undefined,
            candidate_2_votes: v2,
            candidate_3_id: cands[2]?.id || undefined,
            candidate_3_votes: v3,
            rejected_votes: rej,
            form_type: FORM_TYPE_BY_SEAT[seat]
        };

        try {
            if (editId) {
                await Auth.apiFetch(`/api/counting/tallies/${encodeURIComponent(editId)}`, {
                    method: 'PUT',
                    body: JSON.stringify(payload)
                });
                showToast(`Updated tally #${editId}. Click Transmit to publish to live totals.`);
            } else {
                await Auth.apiFetch('/api/counting/tallies', {
                    method: 'POST',
                    body: JSON.stringify(payload)
                });
                showToast('Votes count saved as Draft. Click "Transmit" to display in Total Votes Counted.');
            }
            resetTallyForm();
            await refreshTalliesQueue();
        } catch (err) {
            showToast(err.message, true);
        }
    }

    function resetTallyForm() {
        const editId = document.getElementById('tally-edit-id');
        if (editId) editId.value = '';
        ['tally-c1-votes', 'tally-c2-votes', 'tally-c3-votes', 'tally-rejected-votes'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.value = '0';
        });
        const btn = document.getElementById('btn-save-tally');
        if (btn) btn.innerHTML = '<i class="fa fa-floppy-disk"></i> Save Votes Count (Draft)';
        updateTallyCapAndTwin();
    }

    async function handleFormImageUpload(e) {
        e.preventDefault();
        const stationId = Number(document.getElementById('tally-station-select')?.value || 0);
        const seat = document.getElementById('tally-seat-select')?.value || AppState.seat;
        const fileInput = document.getElementById('statutory-form-file');
        const file = fileInput?.files?.[0];

        if (!stationId) {
            showToast('Select a polling station before uploading a statutory form image.', true);
            return;
        }
        if (!file) {
            showToast('Choose a PNG, JPEG, WEBP, or PDF file (max 5MB).', true);
            return;
        }
        if (file.size > 5 * 1024 * 1024) {
            showToast('File exceeds 5MB security cap.', true);
            return;
        }

        const fd = new FormData();
        fd.append('file', file);
        fd.append('station_id', String(stationId));
        fd.append('seat_type', seat);

        try {
            await Auth.apiFetch('/api/forms/upload', {
                method: 'POST',
                body: fd
            });
            fileInput.value = '';
            showToast('Statutory form image validated & uploaded securely.');
            await refreshPortalStationCandidates();
        } catch (err) {
            showToast(err.message, true);
        }
    }

    async function refreshTalliesQueue() {
        try {
            const data = await Auth.apiFetch(`/api/counting/tallies?seat_type=${encodeURIComponent(AppState.seat)}&limit=25`);
            const items = data.items || [];
            const tbody = document.getElementById('tallies-queue-tbody');
            if (!tbody) return;
            if (!items.length) {
                tbody.innerHTML = '<tr><td colspan="5" style="text-align:center;color:var(--text-muted);padding:1.25rem;">No recorded tallies for this seat yet.</td></tr>';
                return;
            }

            const canPut = Auth.hasPermission('votes_count_put');
            const canTransmit = Auth.hasPermission('tally_transmit');
            const canDel = Auth.hasPermission('votes_count_delete');

            tbody.innerHTML = items.map((t) => `
                <tr>
                    <td>
                        <div style="font-weight:700;font-size:0.8rem;">${esc(t.station_code || `STN-${t.station_id}`)}</div>
                        <div style="font-size:0.7rem;color:var(--text-muted);">${esc(t.station_name || '')}</div>
                    </td>
                    <td style="font-size:0.76rem;">${esc(t.form_type || FORM_TYPE_BY_SEAT[t.seat_type] || t.seat_type)}</td>
                    <td><strong>${Number(t.total_votes_cast || 0)}</strong></td>
                    <td>
                        <span class="status-pill ${t.is_transmitted ? 'status-verified' : 'status-draft'}">
                            ${t.is_transmitted ? 'TRANSMITTED' : 'DRAFT'}
                        </span>
                    </td>
                    <td>
                        <div style="display:flex;gap:0.3rem;flex-wrap:wrap;">
                            ${!t.is_transmitted && canTransmit ? `<button type="button" class="btn-emerald" style="padding:0.22rem 0.5rem;font-size:0.7rem;" data-transmit-tally="${esc(t.id)}"><i class="fa fa-tower-broadcast"></i> Transmit</button>` : ''}
                            ${!t.is_transmitted && canPut ? `<button type="button" class="sim-btn" style="padding:0.22rem 0.45rem;font-size:0.7rem;" data-edit-tally="${esc(t.id)}"><i class="fa fa-pen"></i></button>` : ''}
                            ${canDel ? `<button type="button" class="btn-danger" style="padding:0.22rem 0.45rem;font-size:0.7rem;" data-del-tally="${esc(t.id)}"><i class="fa fa-trash"></i></button>` : ''}
                        </div>
                    </td>
                </tr>
            `).join('');

            tbody.querySelectorAll('[data-transmit-tally]').forEach((btn) => {
                btn.addEventListener('click', async () => {
                    const tid = Number(btn.getAttribute('data-transmit-tally'));
                    try {
                        const res = await Auth.apiFetch(`/api/counting/tallies/${encodeURIComponent(tid)}/transmit`, { method: 'POST' });
                        showToast(`Tally #${tid} transmitted & published to live totals!`);
                        const sigEl = document.getElementById('twin-signature');
                        const stPill = document.getElementById('twin-status-pill');
                        if (sigEl && res.digital_signature) sigEl.textContent = res.digital_signature;
                        if (stPill) {
                            stPill.className = 'status-pill status-verified';
                            stPill.textContent = 'TRANSMITTED & VERIFIED';
                        }
                        await Promise.all([refreshTalliesQueue(), refreshStats(), refreshCounties(), refreshStream()]);
                    } catch (err) {
                        showToast(err.message, true);
                    }
                });
            });

            tbody.querySelectorAll('[data-edit-tally]').forEach((btn) => {
                btn.addEventListener('click', () => {
                    const tid = Number(btn.getAttribute('data-edit-tally'));
                    const t = items.find((x) => Number(x.id) === tid);
                    if (!t) return;
                    document.getElementById('tally-edit-id').value = String(t.id);
                    document.getElementById('tally-seat-select').value = t.seat_type;
                    jumpToStationTallyPortal(t.station_id);
                    document.getElementById('tally-c1-votes').value = String(t.candidate_1_votes || 0);
                    document.getElementById('tally-c2-votes').value = String(t.candidate_2_votes || 0);
                    document.getElementById('tally-c3-votes').value = String(t.candidate_3_votes || 0);
                    document.getElementById('tally-rejected-votes').value = String(t.rejected_votes || 0);
                    const saveBtn = document.getElementById('btn-save-tally');
                    if (saveBtn) saveBtn.innerHTML = `<i class="fa fa-pen"></i> Update Tally #${esc(Number(t.id) || '')}`;
                    updateTallyCapAndTwin();
                });
            });

            tbody.querySelectorAll('[data-del-tally]').forEach((btn) => {
                btn.addEventListener('click', async () => {
                    const tid = Number(btn.getAttribute('data-del-tally'));
                    if (!confirm(`Delete tally #${tid}?`)) return;
                    try {
                        await Auth.apiFetch(`/api/counting/tallies/${encodeURIComponent(tid)}`, { method: 'DELETE' });
                        showToast(`Tally #${tid} deleted.`);
                        await Promise.all([refreshTalliesQueue(), refreshStats(), refreshCounties(), refreshStream()]);
                    } catch (err) {
                        showToast(err.message, true);
                    }
                });
            });
        } catch (err) {
            console.warn('Tallies queue refresh warning:', err.message);
        }
    }

    // ================= SIMULATION ENGINE CONTROLS =================
    function syncSimulationButtons(sim) {
        if (!sim) return;
        AppState.simRunning = Boolean(sim.running);
        const btnPlay = document.getElementById('btn-sim-play');
        const btnPause = document.getElementById('btn-sim-pause');
        const btnSpeed = document.getElementById('btn-sim-speed');
        if (btnPlay) btnPlay.classList.toggle('active', AppState.simRunning);
        if (btnPause) btnPause.classList.toggle('active', !AppState.simRunning);
        if (btnSpeed) btnSpeed.classList.toggle('active', Number(sim.speed || 1) >= 3);
    }

    async function controlSimulation(action, extra = {}) {
        if (!Auth.hasRole('NCA') && !Auth.hasPermission('user_management:manage')) {
            showToast('Simulation controls are restricted to NCA administrators.', true);
            return;
        }
        try {
            const payload = {
                action,
                mode: AppState.mode,
                seat: AppState.seat,
                ...extra
            };
            const data = await Auth.apiFetch('/api/simulation/control', {
                method: 'POST',
                body: JSON.stringify(payload)
            });
            syncSimulationButtons(data);
            if (action === 'reset') {
                showToast('Simulation state reset cleanly.');
            } else if (action === 'trigger_voting_hour' || action === 'trigger_counting_batch') {
                showToast(AppState.mode === 'voting' ? 'Hourly voting batch simulated.' : 'Transmitted counting batch simulated.');
            }
            await Promise.all([refreshStats(), refreshCounties()]);
            if (AppState.mode === 'voting') await refreshVotingRecords();
            else await Promise.all([refreshStream(), refreshTalliesQueue()]);
        } catch (err) {
            showToast(err.message, true);
        }
    }

    // ================= GEMINI AI ELECTORAL ANALYST =================
    function updateChatContextLabel() {
        const el = document.getElementById('chat-context-badge');
        if (el) {
            el.textContent = `Gemini Live Stream Grounding • Mode: ${AppState.mode.toUpperCase()} • Seat: ${SEAT_LABELS[AppState.seat]} • 50,000+ Stations`;
        }
    }

    function initChatWelcome() {
        AppState.chatHistory = [
            {
                role: 'model',
                text: 'Habari! I am the **Decision 2027 AI Electoral Analyst** grounded directly in live telemetry from Kenya\'s **47 Counties, 290 Constituencies, and 50,000+ IEBC Polling Stations** (capped at 700 voters/station and 27,000,000 nationally).\n\nSwitch between **Voting Mode** and **Transmission / Counting Mode** anytime and ask me about:\n- Live KIEMS biometric vs manual identification splits & hourly turnout velocity\n- Article 138(4) Presidential 50%+1 & 24-county threshold math\n- Governor, County Women Rep, Senator, and MP live races',
                ts: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
            }
        ];
        renderChatMessages();
    }

    function renderChatMessages() {
        const container = document.getElementById('chat-messages-container');
        if (!container) return;
        const userName = Auth.AuthState.user?.full_name || Auth.AuthState.user?.username || 'Officer';

        container.innerHTML = AppState.chatHistory.map((m) => {
            const isUser = m.role === 'user';
            const bodyHtml = isUser ? esc(m.text) : Auth.formatMarkdownSafe(m.text);
            return `
                <div class="message-bubble ${isUser ? 'user' : 'ai'}">
                    <div class="message-avatar"><i class="fa ${isUser ? 'fa-user' : 'fa-robot'}"></i></div>
                    <div class="message-content">
                        <div>${bodyHtml}</div>
                        <div class="message-meta">
                            <span>${esc(isUser ? userName : (m.model || 'Gemini AI Analyst'))}</span>
                            <span>•</span>
                            <span>${esc(m.ts || '')}</span>
                        </div>
                    </div>
                </div>
            `;
        }).join('');
        container.scrollTop = container.scrollHeight;
    }

    async function sendChatPrompt(text) {
        const clean = String(text || '').trim();
        if (!clean) return;
        const btn = document.getElementById('btn-chat-send');

        AppState.chatHistory.push({
            role: 'user',
            text: clean,
            ts: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
        });
        renderChatMessages();

        if (btn) btn.disabled = true;
        try {
            const data = await Auth.apiFetch('/api/chat', {
                method: 'POST',
                body: JSON.stringify({
                    message: clean,
                    mode: AppState.mode,
                    seat: AppState.seat,
                    county_id: AppState.seatCountyId ? Number(AppState.seatCountyId) : null,
                    constituency_id: AppState.seatConstituencyId ? Number(AppState.seatConstituencyId) : null
                })
            });
            AppState.chatHistory.push({
                role: 'model',
                text: data.reply || data.text || 'Telemetry analysis complete.',
                model: data.model || 'Gemini AI Analyst',
                ts: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
            });
        } catch (err) {
            AppState.chatHistory.push({
                role: 'model',
                text: `Analyst connection issue: ${err.message}`,
                model: 'System',
                ts: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
            });
        } finally {
            if (btn) btn.disabled = false;
            renderChatMessages();
        }
    }

    // ================= AUDIT TRAIL & PDF EXPORT (CPA2 & NCA ONLY) =================
    async function refreshAuditLogs() {
        const lockedEl = document.getElementById('audit-locked-notice');
        const authContent = document.getElementById('audit-authorized-content');
        const actionsBar = document.getElementById('audit-actions-bar');
        const tbody = document.getElementById('audit-table-body');

        const canViewAudit = Auth.hasPermission('audit_trail_get');
        if (!canViewAudit) {
            if (lockedEl) lockedEl.style.display = 'block';
            if (authContent) authContent.style.display = 'none';
            if (actionsBar) actionsBar.style.display = 'none';
            return;
        }

        if (lockedEl) lockedEl.style.display = 'none';
        if (authContent) authContent.style.display = 'block';
        if (actionsBar) actionsBar.style.display = 'flex';

        try {
            const data = await Auth.apiFetch('/api/audit-logs?limit=50');
            const items = Array.isArray(data) ? data : (data.items || []);
            if (!tbody) return;
            if (!items.length) {
                tbody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:var(--text-muted);padding:1.5rem;">No audit entries recorded yet.</td></tr>';
                return;
            }
            tbody.innerHTML = items.map((l) => {
                const roleRaw = String(l.actor_role || 'SYSTEM').toUpperCase();
                const roleCls = roleRaw.replace(/[^A-Z0-9_-]/g, '') || 'SYSTEM';
                const detailsText = typeof l.details === 'object' && l.details !== null
                    ? JSON.stringify(l.details)
                    : String(l.details || '-');
                return `
                    <tr>
                        <td style="font-size:0.76rem;color:var(--text-muted);white-space:nowrap;">${l.timestamp ? esc(new Date(l.timestamp).toLocaleString()) : '-'}</td>
                        <td>
                            <span class="role-badge role-${roleCls}">${esc(roleRaw)}</span>
                            <span style="margin-left:0.35rem;font-weight:600;font-size:0.82rem;">${esc(l.actor_username || 'system')}</span>
                        </td>
                        <td><span style="font-weight:700;color:#60a5fa;font-size:0.78rem;">${esc(l.action)}</span></td>
                        <td style="font-family:monospace;font-size:0.76rem;color:var(--gold);">${esc(l.station_code || `${l.resource_type || ''}#${l.resource_id || ''}`)}</td>
                        <td style="font-size:0.78rem;max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(detailsText)}">${esc(detailsText)}</td>
                        <td style="font-family:monospace;font-size:0.7rem;color:#34d399;">${esc(String(l.entry_hash || '').slice(0, 14))}…</td>
                    </tr>
                `;
            }).join('');
        } catch (err) {
            if (tbody) {
                tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:#f87171;padding:1.5rem;">${esc(err.message)}</td></tr>`;
            }
        }
    }

    // ================= MODAL HELPERS =================
    function openModal(id) {
        const el = document.getElementById(id);
        if (el) el.classList.add('open');
    }

    function closeModal(id) {
        const el = document.getElementById(id);
        if (el) el.classList.remove('open');
    }

    // ================= EVENT WIRING =================
    function bindEvents() {
        // Header Mode Switcher
        document.getElementById('btn-mode-voting')?.addEventListener('click', () => setAppMode('voting'));
        document.getElementById('btn-mode-counting')?.addEventListener('click', () => setAppMode('counting'));

        // Logout & NCA RBAC Admin
        document.getElementById('btn-logout')?.addEventListener('click', () => Auth.logoutUser());
        document.getElementById('btn-nca-admin')?.addEventListener('click', () => {
            openModal('rbac-admin-modal');
            Auth.loadRbacUsers();
        });
        document.getElementById('rbac-create-user-form')?.addEventListener('submit', (e) => Auth.handleCreateRbacUser(e));

        // 5 Elective Seat buttons
        document.querySelectorAll('.seat-btn').forEach((btn) => {
            btn.addEventListener('click', () => setElectiveSeat(btn.getAttribute('data-seat')));
        });

        document.getElementById('seat-county-select')?.addEventListener('change', async (e) => {
            AppState.seatCountyId = e.target.value;
            if (AppState.seat === 'mp') {
                await populateConstituencyDropdown('seat-constituency-select', AppState.seatCountyId, true);
                AppState.seatConstituencyId = document.getElementById('seat-constituency-select')?.value || '';
            }
            await refreshStats();
        });

        document.getElementById('seat-constituency-select')?.addEventListener('change', async (e) => {
            AppState.seatConstituencyId = e.target.value;
            await refreshStats();
        });

        // Navigation Tabs
        document.querySelectorAll('.tab-btn').forEach((btn) => {
            btn.addEventListener('click', () => setActiveTab(btn.getAttribute('data-tab')));
        });

        // Map Jump & Recenter
        document.getElementById('map-county-jump')?.addEventListener('change', (e) => {
            if (e.target.value && Map3D) Map3D.jumpToCounty(e.target.value);
        });
        document.getElementById('btn-map-recenter')?.addEventListener('click', () => {
            if (Map3D) Map3D.resetCamera();
        });

        // Simulation Buttons
        document.getElementById('btn-sim-pause')?.addEventListener('click', () => controlSimulation('pause'));
        document.getElementById('btn-sim-play')?.addEventListener('click', () => controlSimulation('resume'));
        document.getElementById('btn-sim-speed')?.addEventListener('click', () => {
            AppState.simSpeed = AppState.simSpeed === 3 ? 1 : 3;
            controlSimulation('speed', { speed: AppState.simSpeed });
        });
        document.getElementById('btn-sim-trigger')?.addEventListener('click', () => {
            const act = AppState.mode === 'voting' ? 'trigger_voting_hour' : 'trigger_counting_batch';
            controlSimulation(act);
        });
        document.getElementById('btn-sim-reset')?.addEventListener('click', () => {
            if (confirm('Reset live simulation data?')) controlSimulation('reset');
        });

        // Polling Stations Explorer Filters & Pagination
        let searchDebounce = null;
        document.getElementById('station-search')?.addEventListener('input', () => {
            clearTimeout(searchDebounce);
            searchDebounce = setTimeout(() => {
                AppState.stationsPage = 1;
                refreshStations();
            }, 260);
        });

        document.getElementById('station-county-filter')?.addEventListener('change', async (e) => {
            AppState.stationsPage = 1;
            await populateConstituencyDropdown('station-constituency-filter', e.target.value, false);
            await refreshStations();
        });

        document.getElementById('station-constituency-filter')?.addEventListener('change', () => {
            AppState.stationsPage = 1;
            refreshStations();
        });

        document.getElementById('station-status-filter')?.addEventListener('change', () => {
            AppState.stationsPage = 1;
            refreshStations();
        });

        document.getElementById('btn-prev-page')?.addEventListener('click', () => {
            if (AppState.stationsPage > 1) {
                AppState.stationsPage--;
                refreshStations();
            }
        });

        document.getElementById('btn-next-page')?.addEventListener('click', () => {
            if (AppState.stationsPage < AppState.stationsTotalPages) {
                AppState.stationsPage++;
                refreshStations();
            }
        });

        // Voting Record Modal Triggers & Live Validation
        document.getElementById('btn-open-voting-modal')?.addEventListener('click', () => openVotingRecordModal());
        document.getElementById('btn-open-voting-modal-quick')?.addEventListener('click', () => openVotingRecordModal());
        document.getElementById('vr-station-select')?.addEventListener('change', updateVotingRecordCapMeter);
        document.getElementById('vr-biometric')?.addEventListener('input', updateVotingRecordCapMeter);
        document.getElementById('vr-manual')?.addEventListener('input', updateVotingRecordCapMeter);
        document.getElementById('voting-record-form')?.addEventListener('submit', handleVotingRecordSubmit);
        document.getElementById('voting-hour-filter')?.addEventListener('change', refreshVotingRecords);
        document.getElementById('btn-refresh-voting-records')?.addEventListener('click', refreshVotingRecords);

        // Counting Portal Form & Upload
        document.getElementById('tally-seat-select')?.addEventListener('change', refreshPortalStationCandidates);
        document.getElementById('tally-station-select')?.addEventListener('change', refreshPortalStationCandidates);
        ['tally-c1-votes', 'tally-c2-votes', 'tally-c3-votes', 'tally-rejected-votes'].forEach((id) => {
            document.getElementById(id)?.addEventListener('input', updateTallyCapAndTwin);
        });
        document.getElementById('tally-submit-form')?.addEventListener('submit', handleTallySubmit);
        document.getElementById('btn-reset-tally-form')?.addEventListener('click', resetTallyForm);
        document.getElementById('form-upload-form')?.addEventListener('submit', handleFormImageUpload);
        document.getElementById('btn-refresh-tallies')?.addEventListener('click', refreshTalliesQueue);
        document.getElementById('btn-refresh-stream')?.addEventListener('click', refreshStream);

        let portalSearchTimer = null;
        document.getElementById('tally-station-search')?.addEventListener('input', (e) => {
            clearTimeout(portalSearchTimer);
            const q = e.target.value.trim();
            portalSearchTimer = setTimeout(async () => {
                try {
                    const data = await Auth.apiFetch(`/api/stations?limit=25&search=${encodeURIComponent(q)}`);
                    const items = data.items || [];
                    items.forEach((s) => { AppState.stationLookup[String(s.id)] = s; });
                    populateStationSelectors(items);
                } catch (_err) { /* ignore transient search errors */ }
            }, 260);
        });

        // AI Chat
        document.getElementById('chat-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            const inp = document.getElementById('chat-user-input');
            if (!inp) return;
            const txt = inp.value.trim();
            if (!txt) return;
            inp.value = '';
            sendChatPrompt(txt);
        });
        document.querySelectorAll('[data-prompt]').forEach((btn) => {
            btn.addEventListener('click', () => sendChatPrompt(btn.getAttribute('data-prompt')));
        });
        document.getElementById('btn-chat-clear')?.addEventListener('click', () => {
            initChatWelcome();
            showToast('AI Analyst conversation reset.');
        });

        // Audit Refresh & Official PDF Export
        document.getElementById('btn-refresh-audit')?.addEventListener('click', refreshAuditLogs);
        document.getElementById('btn-export-audit-pdf')?.addEventListener('click', () => {
            if (!Auth.hasPermission('audit_trail_pdf')) {
                showToast('Audit PDF export is restricted to CPA2 and NCA.', true);
                return;
            }
            window.open('/api/audit-logs/export.pdf', '_blank', 'noopener,noreferrer');
        });

        // Close Modal Buttons & Backdrop Click
        document.querySelectorAll('[data-close-modal]').forEach((btn) => {
            btn.addEventListener('click', () => closeModal(btn.getAttribute('data-close-modal')));
        });
        document.querySelectorAll('.modal-overlay').forEach((overlay) => {
            overlay.addEventListener('click', (e) => {
                if (e.target === overlay) overlay.classList.remove('open');
            });
        });
    }

    // ================= BOOTSTRAP =================
    async function initApp() {
        startClocks();
        bindEvents();
        initCharts();

        try {
            AppState.config = await Auth.apiFetch('/api/config');
        } catch (_err) {
            AppState.config = {};
        }

        try {
            await Auth.loadCurrentUser();
        } catch (_err) {
            // apiFetch redirects to /login on 401
            return;
        }

        initChatWelcome();

        // Initialize 2D Map + Three.js 3D Command View
        if (Map3D) {
            await Map3D.init(AppState.config || {}, (countyId) => {
                setActiveTab('tab-stations');
                const sel = document.getElementById('station-county-filter');
                if (sel) {
                    sel.value = String(countyId);
                    sel.dispatchEvent(new Event('change'));
                }
            });
        }

        // Initial parallel telemetry load
        await Promise.all([
            refreshStats(),
            refreshCounties(),
            populateConstituencyDropdown('station-constituency-filter', '', false),
            refreshStations(),
            refreshVotingRecords()
        ]);
        refreshAuditLogs();

        // Live polling loop (lightweight & mode-aware)
        setInterval(() => {
            if (document.hidden) return;
            refreshStats();
            refreshCounties();
            if (AppState.mode === 'counting' && AppState.activeTab === 'tab-stream') {
                refreshStream();
            } else if (AppState.mode === 'voting' && AppState.activeTab === 'tab-stations') {
                refreshVotingRecords();
            }
        }, 4500);
    }

    window.addEventListener('DOMContentLoaded', initApp);
})(window);
