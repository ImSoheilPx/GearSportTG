/*globals tizen, document, window, localStorage, setInterval, clearInterval, setTimeout, XMLHttpRequest*/
/*
 * GearSportTG - Samsung Gear Sport (SM-R600, Tizen 4.0)
 *
 * Reads heart rate through tizen.humanactivitymonitor ('HRM') and POSTs
 * batched samples to the GearSportTG server (server.py on a VPS), which
 * updates the user's Telegram bio via Telethon.
 *
 * Background strategy (Tizen 4.0 web apps have no real background service):
 *  1. config.xml sets background-support="enable" - the app survives being
 *     minimized (Back key calls hide(), not exit()).
 *  2. "Keep screen on" holds SCREEN_NORMAL so the app stays foreground.
 *  3. "Anti-sleep mode" additionally holds CPU_AWAKE and re-launches the
 *     app into the foreground whenever the screen wakes up.
 *  4. Whenever the app becomes visible again (or the screen wakes), it
 *     back-fills missed samples from the system HR recorder (the data
 *     Samsung Health keeps writing) and flushes the buffer immediately.
 *  Note: Tizen may still suspend hidden web apps after a while - the
 *  recorder back-fill on wake compensates for that.
 *
 * API contract - every POST body is JSON:
 * {
 *   "device": { "model": "SM-R600", "platform": "Tizen",
 *               "platformVersion": "4.0.0.7", "appVersion": "1.1.0" },
 *   "sentAt": "2026-12-09T10:00:00.000Z",
 *   "count": 12,
 *   "samples": [ { "t": 1765276800123, "bpm": 72, "rr": [812.5, 798] }, ... ]
 * }
 * Auth: optional "X-API-Key" header (must match the key printed by server.py).
 * Server: any HTTP 2xx marks the batch delivered. Requests carry
 * "Origin: file://" - the server accepts any origin.
 */
(function () {
	'use strict';

	var SETTINGS_KEY = 'gearsporttg.settings.v1';
	var PRIV_HEALTHINFO = 'http://tizen.org/privilege/healthinfo';
	var MAX_BUFFER = 1000;            /* ~17 min of live samples, memory guard */
	var MAX_BATCH = 200;              /* samples per HTTP request */
	var REQUEST_TIMEOUT_MS = 10000;

	var DEFAULT_SETTINGS = {
		apiUrl: 'http://127.0.0.1:8080/api/heart-rate',
		apiKey: '',
		sendIntervalSec: 15,
		keepScreenOn: true,
		antiSleep: false
	};

	var settings = loadSettings();
	var buffer = [];
	var running = false;
	var sending = false;
	var gotFirstSample = false;
	var currentBpm = null;
	var lastRR = null;
	var sendTimer = null;
	var demoTimer = null;
	var lastSend = { ok: null, when: null, info: '' };
	var lastBackfillMs = 0;
	var demoMode = (typeof tizen === 'undefined'); /* browser preview fallback */

	var el = {};

	/* ---------------- helpers ---------------- */

	function $(id) { return document.getElementById(id); }

	function setText(node, txt) { if (node) { node.textContent = txt; } }

	function pad2(n) { return (n < 10 ? '0' : '') + n; }

	function fmtClock(d) {
		return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
	}

	function loadSettings() {
		var raw = null, s = {}, out = {};
		try { raw = localStorage.getItem(SETTINGS_KEY); } catch (e) { raw = null; }
		try { s = JSON.parse(raw || '{}') || {}; } catch (e) { s = {}; }
		out.apiUrl = (typeof s.apiUrl === 'string' && s.apiUrl) ? s.apiUrl : DEFAULT_SETTINGS.apiUrl;
		out.apiKey = (typeof s.apiKey === 'string') ? s.apiKey : DEFAULT_SETTINGS.apiKey;
		var iv = parseInt(s.sendIntervalSec, 10);
		out.sendIntervalSec = (iv >= 5 && iv <= 3600) ? iv : DEFAULT_SETTINGS.sendIntervalSec;
		out.keepScreenOn = (typeof s.keepScreenOn === 'boolean') ? s.keepScreenOn : DEFAULT_SETTINGS.keepScreenOn;
		out.antiSleep = (typeof s.antiSleep === 'boolean') ? s.antiSleep : DEFAULT_SETTINGS.antiSleep;
		return out;
	}

	function persistSettings() {
		try { localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings)); } catch (e) { /* storage blocked */ }
	}

	function capability(name, fallback) {
		if (demoMode) { return fallback; }
		try {
			var v = tizen.systeminfo.getCapability(name);
			return (v === undefined || v === null || v === '') ? fallback : v;
		} catch (e) { return fallback; }
	}

	function appVersion() {
		try { return tizen.application.getAppInformation().version; } catch (e) { return '1.1.0'; }
	}

	/* ---------------- UI state ---------------- */

	function setStatus(txt, cls) {
		setText(el.status, txt);
		el.status.className = 'status' + (cls ? ' ' + cls : '');
	}

	function updateBpmUI() {
		setText(el.bpm, (currentBpm === null || currentBpm === 0) ? '--' : String(currentBpm));
		if (lastRR && lastRR.length) {
			setText(el.rr, 'RR ' + Math.round(lastRR[0]) + ' ms');
		} else {
			setText(el.rr, '');
		}
		setText(el.bufferCount, 'buffer: ' + buffer.length);
	}

	function updateToggleBtn() {
		setText(el.btnToggle, running ? 'Stop' : 'Start');
	}

	function updateLastSend() {
		if (lastSend.when === null) { setText(el.lastSend, ''); return; }
		var tag = lastSend.ok ? 'sent' : 'send FAILED';
		var info = lastSend.info ? ' (' + lastSend.info + ')' : '';
		setText(el.lastSend, tag + ' ' + fmtClock(lastSend.when) + info);
	}

	function showMain() {
		el.mainPage.className = 'page';
		el.settingsPage.className = 'page settings hidden';
	}

	function showSettings() {
		el.apiInput.value = settings.apiUrl;
		el.apiKeyInput.value = settings.apiKey;
		el.intervalInput.value = String(settings.sendIntervalSec);
		el.screenOnInput.checked = !!settings.keepScreenOn;
		el.cpuAwakeInput.checked = !!settings.antiSleep;
		el.mainPage.className = 'page hidden';
		el.settingsPage.className = 'page settings';
	}

	/* ---------------- power / background ---------------- */

	function applyLocks() {
		if (demoMode) { return; }
		if (settings.keepScreenOn) {
			try { tizen.power.request('SCREEN', 'SCREEN_NORMAL'); } catch (e) { /* non-fatal */ }
		}
		if (settings.antiSleep) {
			try { tizen.power.request('CPU', 'CPU_AWAKE'); } catch (e) { /* non-fatal */ }
		}
	}

	function releaseScreenLock() {
		if (demoMode) { return; }
		try { tizen.power.release('SCREEN'); } catch (e) { /* non-fatal */ }
	}

	function releaseAllLocks() {
		if (demoMode) { return; }
		try { tizen.power.release('SCREEN'); } catch (e) { /* non-fatal */ }
		try { tizen.power.release('CPU'); } catch (e) { /* non-fatal */ }
	}

	function relaunchSelf() {
		try {
			var app = tizen.application.getCurrentApplication();
			tizen.application.launch(app.appInfo.id, function () { /* relaunched */ },
				function () { /* refused - ignore */ });
		} catch (e) { /* privilege missing */ }
	}

	function onDeviceWake() {
		if (!running) { return; }
		backfillRecorder();
		if (settings.antiSleep) { relaunchSelf(); }
	}

	function registerScreenListener() {
		if (demoMode) { return; }
		try {
			tizen.power.setScreenStateChangeListener(function (prev, curr) {
				if (curr === 'SCREEN_NORMAL' && prev === 'SCREEN_OFF') {
					onDeviceWake();
				}
			});
		} catch (e) { /* API unavailable on this firmware */ }
	}

	/* Recorder back-fill: when the app was suspended, Samsung Health may
	   still have been recording HR - pull it in so nothing is lost. */
	function backfillRecorder() {
		if (demoMode || !window.tizen ||
			!tizen.humanactivitymonitor || !tizen.humanactivitymonitor.readRecorderData) {
			return;
		}
		var nowMs = Date.now();
		/* look back up to 1h on the first call, then only the gap since last time */
		var since = lastBackfillMs ? lastBackfillMs : (nowMs - 3600 * 1000);
		lastBackfillMs = nowMs;
		var query = { startTime: since / 1000, endTime: nowMs / 1000 };
		try {
			tizen.humanactivitymonitor.readRecorderData('HRM', query, function (records) {
				if (!records || !records.length) { return; }
				var added = 0;
				for (var i = 0; i < records.length; i++) {
					var rec = records[i];
					var st = rec.startTime * 1000, et = rec.endTime * 1000;
					var vals = rec.values || [];
					for (var j = 0; j < vals.length; j++) {
						var v = vals[j];
						if (v < 20 || v > 250) { continue; }
						var t = Math.round(vals.length > 1 ? st + ((et - st) * j / (vals.length - 1)) : st);
						buffer.push({ t: t, bpm: v });
						added++;
					}
				}
				if (added > 0) {
					buffer.sort(function (a, b) { return a.t - b.t; });
					if (buffer.length > MAX_BUFFER) {
						buffer.splice(0, buffer.length - MAX_BUFFER);
					}
					updateBpmUI();
					sendBatch(false);
					setStatus('backfill +' + added, 'ok');
				}
			}, function () { /* no recorder data - fine */ });
		} catch (e) { /* recorder unsupported on this firmware */ }
	}

	/* ---------------- sensor ---------------- */

	function requestHealthPermission(cb) {
		if (demoMode) { cb(null); return; }
		if (!tizen.ppm || !tizen.ppm.requestPermission) { cb(null); return; }
		try {
			tizen.ppm.requestPermission(PRIV_HEALTHINFO,
				function () { cb(null); },
				function (err) { cb(err); });
		} catch (e) { cb(e); }
	}

	function onHrData(info) {
		currentBpm = info.heartRate;
		lastRR = info.rRInterval || info.rrInterval || null;
		if (info.heartRate > 0) {
			var sample = { t: Date.now(), bpm: info.heartRate };
			if (lastRR && lastRR.length) { sample.rr = lastRR; }
			buffer.push(sample);
			if (buffer.length > MAX_BUFFER) {
				buffer.splice(0, buffer.length - MAX_BUFFER);
			}
		}
		if (!gotFirstSample) {
			gotFirstSample = true;
			setStatus('running');
		}
		updateBpmUI();
	}

	function onHrError(err) {
		setStatus('sensor error: ' + (err && err.message ? err.message : 'unknown'), 'err');
	}

	function startSendTimer() {
		stopSendTimer();
		sendTimer = setInterval(function () { sendBatch(false); },
			Math.max(5, settings.sendIntervalSec) * 1000);
	}

	function stopSendTimer() {
		if (sendTimer !== null) { clearInterval(sendTimer); sendTimer = null; }
	}

	function startSensor() {
		if (running) { return; }
		setStatus('requesting permission…');
		requestHealthPermission(function (permErr) {
			if (permErr) {
				setStatus('permission denied', 'err');
				return;
			}
			try {
				tizen.humanactivitymonitor.start('HRM', onHrData, onHrError);
			} catch (e) {
				setStatus('HRM start failed: ' + e.message, 'err');
				return;
			}
			running = true;
			gotFirstSample = false;
			updateToggleBtn();
			applyLocks();
			startSendTimer();
			if (!gotFirstSample) { setStatus('measuring…'); }
		});
	}

	function stopSensor() {
		if (running) {
			try { tizen.humanactivitymonitor.stop('HRM'); } catch (e) { /* already stopped */ }
		}
		if (demoTimer !== null) { clearInterval(demoTimer); demoTimer = null; }
		running = false;
		releaseAllLocks();
		stopSendTimer();
		updateToggleBtn();
		setStatus('stopped');
		updateBpmUI();
	}

	function toggleSensor() {
		if (running) { stopSensor(); } else { startSensor(); }
	}

	/* ---------------- sending ---------------- */

	function postJSON(url, obj, cb) {
		var xhr = new XMLHttpRequest();
		xhr.open('POST', url, true);
		xhr.timeout = REQUEST_TIMEOUT_MS;
		if (settings.apiKey) { xhr.setRequestHeader('X-API-Key', settings.apiKey); }
		xhr.onload = function () { cb(null, xhr.status, xhr.responseText); };
		xhr.onerror = function () { cb(new Error('network error'), 0); };
		xhr.ontimeout = function () { cb(new Error('timeout'), 0); };
		xhr.send(JSON.stringify(obj));
	}

	function buildPayload(batch) {
		return {
			device: {
				model: capability('http://tizen.org/system/model_name', 'SM-R600'),
				platform: 'Tizen',
				platformVersion: capability('http://tizen.org/feature/platform.version', '4.0'),
				appVersion: appVersion()
			},
			sentAt: new Date().toISOString(),
			count: batch.length,
			samples: batch
		};
	}

	function sendBatch(manual) {
		if (sending) { return; }
		if (buffer.length === 0) {
			if (manual) { setStatus('buffer empty', 'warn'); }
			return;
		}
		if (!settings.apiUrl) {
			setStatus('server URL missing', 'err');
			return;
		}
		sending = true;
		var batch = buffer.slice(0, MAX_BATCH);
		postJSON(settings.apiUrl, buildPayload(batch), function (err, status) {
			sending = false;
			if (!err && status >= 200 && status < 300) {
				buffer.splice(0, batch.length);
				lastSend = { ok: true, when: new Date(), info: '' };
				setStatus(running ? (gotFirstSample ? 'running' : 'measuring…') : 'stopped');
			} else if (status === 401) {
				lastSend = { ok: false, when: new Date(), info: 'HTTP 401' };
				setStatus('send failed: bad API key', 'err');
			} else {
				var info = err ? String(err.message || err) : ('HTTP ' + status);
				lastSend = { ok: false, when: new Date(), info: info };
				setStatus('send failed: ' + info, 'err');
			}
			updateLastSend();
			updateBpmUI();
		});
	}

	/* ---------------- demo mode (browser preview only) ---------------- */

	function startDemo() {
		setStatus('DEMO - browser preview (no watch API)', 'warn');
		demoTimer = setInterval(function () {
			var bpm = 66 + Math.floor(Math.random() * 22);
			onHrData({ heartRate: bpm, rRInterval: [810 + Math.round(Math.random() * 40)] });
		}, 1000);
	}

	/* ---------------- init ---------------- */

	function init() {
		el.mainPage = $('main-page');
		el.settingsPage = $('settings-page');
		el.bpm = $('bpm-value');
		el.rr = $('rr-line');
		el.status = $('status');
		el.lastSend = $('last-send');
		el.bufferCount = $('buffer-count');
		el.btnToggle = $('btn-toggle');
		el.btnSettings = $('btn-settings');
		el.apiInput = $('api-url');
		el.apiKeyInput = $('api-key');
		el.intervalInput = $('interval');
		el.screenOnInput = $('screen-on');
		el.cpuAwakeInput = $('cpu-awake');
		el.btnSave = $('btn-save');
		el.btnTest = $('btn-test');
		el.btnBack = $('btn-back');

		el.btnToggle.addEventListener('click', toggleSensor);
		el.btnSettings.addEventListener('click', showSettings);
		el.btnBack.addEventListener('click', showMain);

		el.btnSave.addEventListener('click', function () {
			var url = (el.apiInput.value || '').replace(/^\s+|\s+$/g, '');
			var key = (el.apiKeyInput.value || '').replace(/^\s+|\s+$/g, '');
			var iv = parseInt(el.intervalInput.value, 10);
			if (url) { settings.apiUrl = url; }
			settings.apiKey = key;
			if (iv >= 5 && iv <= 3600) { settings.sendIntervalSec = iv; }
			settings.keepScreenOn = !!el.screenOnInput.checked;
			settings.antiSleep = !!el.cpuAwakeInput.checked;
			persistSettings();
			if (running) {
				startSendTimer();
				releaseAllLocks();
				applyLocks();
			}
			showMain();
			setStatus('settings saved', 'ok');
		});

		el.btnTest.addEventListener('click', function () {
			var url = (el.apiInput.value || '').replace(/^\s+|\s+$/g, '');
			if (!url) { setStatus('server URL missing', 'err'); return; }
			setStatus('sending test…');
			postJSON(url, {
				test: true,
				device: {
					model: capability('http://tizen.org/system/model_name', 'SM-R600'),
					platform: 'Tizen',
					platformVersion: capability('http://tizen.org/feature/platform.version', '4.0'),
					appVersion: appVersion()
				},
				sentAt: new Date().toISOString()
			}, function (err, status) {
				if (!err && status >= 200 && status < 300) {
					setStatus('test OK (HTTP ' + status + ')', 'ok');
				} else if (status === 401) {
					setStatus('test failed: bad API key', 'err');
				} else {
					setStatus('test failed: ' + (err ? err.message : 'HTTP ' + status), 'err');
				}
			});
		});

		/* Hardware back key: settings -> main, main -> minimize (NOT exit,
		   so the app keeps running in the background per background-support) */
		document.addEventListener('tizenhwkey', function (e) {
			if (e.keyName === 'back') {
				if (el.settingsPage.className.indexOf('hidden') === -1) {
					showMain();
				} else {
					try { tizen.application.getCurrentApplication().hide(); } catch (ig) { /* preview */ }
				}
			}
		});

		/* Resume housekeeping whenever the app becomes visible again */
		document.addEventListener('visibilitychange', function () {
			if (document.hidden) {
				releaseScreenLock(); /* let the screen sleep while minimized */
			} else if (running) {
				applyLocks();
				backfillRecorder();
				sendBatch(false);
				setStatus('resumed');
			}
		});

		registerScreenListener();

		updateBpmUI();
		updateToggleBtn();
		updateLastSend();
		setStatus('ready');

		if (demoMode) { startDemo(); }
	}

	init();
})();
