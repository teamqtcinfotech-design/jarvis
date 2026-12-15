package com.qtcinfotech.jarvis.wake

import android.Manifest
import android.app.ActivityManager
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.ToneGenerator
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.util.Log
import androidx.core.content.ContextCompat
import org.json.JSONObject
import kotlin.math.abs
import kotlin.math.sqrt

/**
 * Foreground service that runs whenever someone is signed in on this phone:
 *
 *  - always: checks the server every half minute for reminders due now and messages that just arrived, and
 *    speaks or shows them while the app is closed (ReminderWatcher);
 *  - when "Hey JARVIS" is on: also listens for the wake word on the phone (no audio leaves it).
 *
 * A permanent notification shows while it runs. The microphone part can be switched on and off without
 * stopping the watcher.
 *
 * Making "Hey JARVIS" catch on the first try:
 *  - the processor is kept awake while listening (otherwise Android dozes with the screen off and the first
 *    words are lost);
 *  - quiet or distant speech is brought up to a normal level before it is judged;
 *  - two slices in a row above a lower bar also count, not only one very confident slice;
 *  - the microphone is reopened if Android silences it or hands it to another app and does not give it back;
 *  - after the microphone was lent to JARVIS's own listening, the detector starts from a clean slate.
 */
class WakeService : Service() {
    private lateinit var notifier: WakeNotifier
    private var audioThread: Thread? = null
    @Volatile private var stopped = false
    @Volatile private var micStopped = false
    /** Ask the listening thread to close and reopen the microphone (the app came to the front, or it was silenced). */
    @Volatile private var reopenMic = false
    /** "Hey JARVIS" is on; off = the microphone opens only while JARVIS talks (barge-in), never to judge the wake word. */
    @Volatile private var wakeWordOn = false
    /** The listener file loaded by the running microphone thread (a new wake word in Settings means a fresh one). */
    @Volatile private var loadedModel = ""
    private var watcherThread: HandlerThread? = null
    private var watcher: ReminderWatcher? = null
    @Volatile private var loop: ConversationLoop? = null
    /** The closed-app conversation on the live voice line (the phone's recogniser, `loop`, is the fallback). */
    @Volatile private var liveLoop: LiveLoop? = null
    /** One beep player for the life of the service (a new one for every wake-up is never given back to Android). */
    private var beep: ToneGenerator? = null
    /** The floating JARVIS button over other apps (FloatingBubble): a tap talks, like "Hey JARVIS". */
    private var bubble: FloatingBubble? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        notifier = WakeNotifier(this)
        current = this
        WakeBus.stateListener = { Handler(Looper.getMainLooper()).post { refreshBubble() } }
        // He unlocked the phone: he is here (his rule, 26 Nov 2026), and what was held while he was away is counted.
        // The screen's on and off moments are kept too (a screen on for longer than its own timeout is being used).
        WakeBus.loadPresent(this)
        try {
            // (A system broadcast still reaches a receiver that is not exported, which Android 14 insists on.)
            val filter = IntentFilter().apply {
                addAction(Intent.ACTION_USER_PRESENT)
                addAction(Intent.ACTION_SCREEN_ON)
                addAction(Intent.ACTION_SCREEN_OFF)
            }
            ContextCompat.registerReceiver(this, presentReceiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
        } catch (e: Throwable) {
            Log.w(TAG, "could not watch for unlocks: ${e.message}")
        }
    }

    private val presentReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            when (intent?.action) {
                Intent.ACTION_SCREEN_ON -> WakeBus.screenOnSince = System.currentTimeMillis()
                Intent.ACTION_SCREEN_OFF -> WakeBus.screenOnSince = 0L
                Intent.ACTION_USER_PRESENT -> {
                    WakeBus.notePresent(this@WakeService)
                    if (WakeBus.screenOnSince == 0L) WakeBus.screenOnSince = System.currentTimeMillis()
                    val w = watcher ?: return
                    watcherThread?.looper?.let { Handler(it).postDelayed({ if (!stopped) w.onBack() }, 1_500) }
                }
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            WakeBus.prefs(this).edit().putBoolean(WakeBus.KEY_ENABLED, false).apply()
            WatchdogReceiver.cancel(this)
            stopSelf()
            return START_NOT_STICKY
        }
        if (intent?.action == ACTION_TALK) {
            // The notification's "Talk to JARVIS" (the lock screen too) or the floating button: the same as "Hey JARVIS",
            // but a tap: he meant it.
            WakeBus.wakeKind = "tap"
            WakeBus.notePresent(this)
            if (!WakeBus.running) WakeService.start(this)  // the service had died: come up properly first
            Handler(Looper.getMainLooper()).postDelayed({ onWakeWord() }, if (WakeBus.running) 0L else 600L)
            return START_STICKY
        }
        val prefs = WakeBus.prefs(this)
        val micAllowed = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        val noMic = intent?.getBooleanExtra(EXTRA_NO_MIC, false) == true
        // The microphone part runs for "Hey JARVIS", and also for barge-in alone: with the wake word off, the
        // microphone opens only while JARVIS is talking, so he can still talk over anything it says.
        wakeWordOn = prefs.getBoolean(WakeBus.KEY_WAKE_WORD, false)
        val wantMic = (wakeWordOn || prefs.getBoolean(WakeBus.KEY_BARGE_IN, true)) && micAllowed && !noMic

        // Android may refuse the microphone type when the service is (re)started from the background.
        // Never crash for that: fall back to watch-only, and the app upgrades it the next time it is opened.
        val listening = startInForeground(wantMic)
        if (listening) notifier.cancelSwitchOn()
        val model = prefs.getString(WakeBus.KEY_WAKE_MODEL, WakeBus.DEFAULT_WAKE_MODEL) ?: WakeBus.DEFAULT_WAKE_MODEL
        if (listening && audioThread != null && loadedModel != model) stopListening()  // another wake word: a fresh listener
        if (listening && audioThread == null) startListening()
        else if (listening) reopenMic = true          // started again from the app: take a fresh microphone
        if (!listening && audioThread != null) stopListening()
        if (watcherThread == null) startWatcher()
        WakeBus.running = true
        WakeBus.listening = listening && wakeWordOn
        WakeBus.micBlocked = false
        // If the phone kills this service (Xiaomi does when the app is swiped away), the alarm brings it back.
        WatchdogReceiver.schedule(this)
        prefetchGreetings()
        // The walkie-talkie line lives as long as this service does; with the app closed, an incoming talk shows
        // the full-screen card (the sound plays either way).
        WalkieEngine.serviceListener = { event, data ->
            if (event == "incoming" && !WakeBus.appInForeground) {
                notifier.showIncomingTalk(data.optJSONObject("from")?.optString("name") ?: "Someone", data.optString("talk"))
            } else if (event == "ended" || event == "state") {
                notifier.cancelIncomingTalk()
            }
        }
        WalkieEngine.start(this)
        refreshBubble()
        return START_STICKY
    }

    /** The floating button shows while it is switched on (the app's setting, handed over at every start) and allowed,
     *  the app is not in front and no voice-only conversation is showing its strip; otherwise it goes. Called at every
     *  start and on every such change (WakeBus.stateListener). */
    private fun refreshBubble() {
        val wanted = !stopped && WakeBus.prefs(this).getBoolean(WakeBus.KEY_BUBBLE, true) && !WakeBus.appInForeground && !WakeBus.inConversation
        val b = bubble ?: FloatingBubble(this) { onBubbleTap() }.also { bubble = it }
        if (wanted && b.canShow()) b.show() else b.hide()
    }

    /** Returns whether the service is now a microphone service. */
    private fun startInForeground(wantMic: Boolean): Boolean {
        fun go(mic: Boolean) {
            val notification = notifier.serviceNotification(listening = mic)
            when {
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE ->
                    startForeground(WakeNotifier.SERVICE_ID, notification,
                        if (mic) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.R ->
                    startForeground(WakeNotifier.SERVICE_ID, notification,
                        if (mic) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else ServiceInfo.FOREGROUND_SERVICE_TYPE_MANIFEST)
                else -> startForeground(WakeNotifier.SERVICE_ID, notification)
            }
        }
        if (wantMic) {
            try {
                go(true)
                return true
            } catch (e: Exception) {
                Log.w(TAG, "Microphone service refused from the background (${e.javaClass.simpleName}); watching only for now")
            }
        }
        try {
            go(false)
        } catch (e: Exception) {
            Log.e(TAG, "Could not start in the foreground", e)
        }
        return false
    }

    private fun prefetchGreetings() {
        val prefs = WakeBus.prefs(this)
        val address = prefs.getString(WakeBus.KEY_ADDRESS, "Sir") ?: "Sir"
        val addressHi = prefs.getString(WakeBus.KEY_ADDRESS_HI, address) ?: address
        val isMd = prefs.getBoolean(WakeBus.KEY_IS_MD, address == "Sir")
        val lines = if (isMd) listOf("जी $addressHi?", "$addressHi?", "Done.") else listOf("जी?", "$address?", "Done.")
        GrokVoice.prefetch(this, lines)
    }

    private fun stopListening() {
        micStopped = true
        val old = audioThread
        audioThread = null
        old?.interrupt()
        try {
            old?.join(1500)  // let it close the microphone before anything else opens one
        } catch (_: InterruptedException) {
        }
        WakeBus.listening = false
        Log.i(TAG, "microphone part off; still watching for reminders and messages")
    }

    /**
     * [forTalk]: the microphone as a phone call uses it, so the phone's echo canceller takes JARVIS's own voice out
     * of what is heard and only the person in the room is left (barge-in). Otherwise the plain recognition microphone.
     */
    private fun openRecorder(forTalk: Boolean = false): AudioRecord? {
        val minBuf = AudioRecord.getMinBufferSize(WakeDetector.SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        return try {
            val record = AudioRecord(
                if (forTalk) MediaRecorder.AudioSource.VOICE_COMMUNICATION else MediaRecorder.AudioSource.VOICE_RECOGNITION,
                WakeDetector.SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(minBuf, WakeDetector.CHUNK * 8),
            )
            if (record.state != AudioRecord.STATE_INITIALIZED) {
                record.release()
                null
            } else record
        } catch (e: Exception) {
            Log.w(TAG, "Microphone not available: ${e.message}")
            null
        }
    }

    private fun startListening() {
        stopped = false
        micStopped = false
        reopenMic = false
        val model = WakeBus.prefs(this).getString(WakeBus.KEY_WAKE_MODEL, WakeBus.DEFAULT_WAKE_MODEL) ?: WakeBus.DEFAULT_WAKE_MODEL
        val phrase = WakeBus.wakePhrase(this)
        loadedModel = model
        audioThread = Thread({
            val detector = try {
                WakeDetector(this, model)
            } catch (e: Throwable) {
                Log.e(TAG, "Could not load the wake-word models", e)
                WakeBus.listening = false
                return@Thread
            }
            // Keep the processor awake while listening; without this Android dozes with the screen off and
            // the first "Hey JARVIS" (or two) is simply not heard.
            val wakeLock = (getSystemService(Context.POWER_SERVICE) as PowerManager)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "jarvis:wakeword").apply { setReferenceCounted(false) }
            var record: AudioRecord? = null
            val chunk = ShortArray(WakeDetector.CHUNK)
            val boosted = ShortArray(WakeDetector.CHUNK)
            var recording = false
            var failures = 0
            var silentChunks = 0
            var envelope = 0.0
            var prevScore = 0f
            var streak = 0        // slices in a row scoring at least STREAK_THRESHOLD
            var cooldownUntil = 0L
            var windowMax = 0f
            var windowLevel = 0.0
            var windowGain = 0.0
            var windowChunks = 0
            var lastReport = System.currentTimeMillis()
            // Barge-in: while JARVIS talks, the microphone stays open just to hear whether HE starts talking. The
            // first moments of each sentence set the baseline (the phone's own voice reaching its microphone); a
            // sound well above that, held for a few slices, is him, and JARVIS stops and listens.
            var bargeSince = 0L           // the stretch of talking being measured (TtsEngine.talkingSince)
            var bargeBase = 0.0           // loudest slice during the baseline window
            var bargeBaseSlices = 0
            var bargeRun = 0              // slices in a row above the bar
            var bargeRunPeak = 0.0        // the loudest of them
            var bargeLogged = false
            var recordForTalk = false     // the open microphone is the echo-cancelled one
            var echo: android.media.audiofx.AcousticEchoCanceler? = null
            var noise: android.media.audiofx.NoiseSuppressor? = null

            fun closeRecorder() {
                try {
                    if (recording) record?.stop()
                } catch (_: Throwable) {
                }
                try {
                    record?.release()
                } catch (_: Throwable) {
                }
                try {
                    echo?.release()
                } catch (_: Throwable) {
                }
                try {
                    noise?.release()
                } catch (_: Throwable) {
                }
                echo = null
                noise = null
                record = null
                recording = false
                WakeBus.micHeld = false
            }

            Log.i(TAG, "Listening for $phrase (models loaded: $model)")
            try {
                wakeLock.acquire()
                while (!stopped && !micStopped) {
                    // A voice conversation that is no longer running must never keep "Hey JARVIS" switched off.
                    if (WakeBus.inConversation && loop?.active != true && liveLoop?.active != true) WakeBus.inConversation = false
                    // While JARVIS itself is talking the microphone is kept (for barge-in) unless the app asked for
                    // silence; while JARVIS or the app is LISTENING the microphone must be let go.
                    val talking = TtsEngine.speaking && WakeBus.prefs(this).getBoolean(WakeBus.KEY_BARGE_IN, true)
                    val aside = WakeBus.paused || (WakeBus.inConversation && !talking) || (WakeBus.appInForeground && WakeBus.listener == null)
                        || (!wakeWordOn && !talking)  // barge-in only: nothing to listen for while JARVIS is quiet
                    if (aside) {
                        // Someone else needs the mic (JARVIS itself is listening or talking): let it go completely.
                        if (record != null) {
                            closeRecorder()
                            Log.i(TAG, "paused: microphone released")
                        }
                        Thread.sleep(80)
                        continue
                    }
                    if (reopenMic) {
                        reopenMic = false
                        closeRecorder()
                    }
                    // Talking and not talking use different microphones (echo-cancelled / plain): switch when it changes.
                    if (record != null && recordForTalk != talking) closeRecorder()
                    if (record == null) {
                        if (!talking) Thread.sleep(120)  // give whoever had the microphone a moment to let go
                        record = openRecorder(talking)
                        if (record == null) {
                            Thread.sleep(if (talking) 200 else 800)
                            continue
                        }
                        recordForTalk = talking
                        if (talking) {
                            val session = record!!.audioSessionId
                            try {
                                if (android.media.audiofx.AcousticEchoCanceler.isAvailable()) {
                                    echo = android.media.audiofx.AcousticEchoCanceler.create(session)?.also { it.enabled = true }
                                }
                                if (android.media.audiofx.NoiseSuppressor.isAvailable()) {
                                    noise = android.media.audiofx.NoiseSuppressor.create(session)?.also { it.enabled = true }
                                }
                            } catch (e: Throwable) {
                                Log.w(TAG, "echo canceller not available: ${e.message}")
                            }
                            Log.i(TAG, "barge-in: echo-cancelled microphone open (canceller ${if (echo?.enabled == true) "on" else "off"})")
                        }
                    }
                    val rec = record ?: continue
                    if (!recording) {
                        try {
                            rec.startRecording()
                        } catch (e: Throwable) {
                            Log.w(TAG, "could not start recording: ${e.message}")
                        }
                        if (rec.recordingState != AudioRecord.RECORDSTATE_RECORDING) {
                            closeRecorder()
                            Thread.sleep(500)
                            continue
                        }
                        recording = true
                        WakeBus.micHeld = true
                        failures = 0
                        silentChunks = 0
                        prevScore = 0f
                        streak = 0
                        envelope = 0.0
                        detector.reset()  // nothing from before the pause may colour the first second back
                        Log.i(TAG, "listening again")
                    }

                    var got = 0
                    while (got < chunk.size && !stopped && !micStopped) {
                        val n = rec.read(chunk, got, chunk.size - got)
                        if (n <= 0) break
                        got += n
                    }
                    if (got < chunk.size) {
                        failures += 1
                        if (failures >= 5) {
                            Log.w(TAG, "microphone stopped delivering sound; reopening it")
                            closeRecorder()
                            failures = 0
                        }
                        Thread.sleep(60)
                        continue
                    }
                    failures = 0

                    // Level of this slice, and whether Android is feeding pure digital silence (it does that when
                    // another app has taken the microphone, or when the service was started in the background).
                    var sum = 0.0
                    var peak = 0
                    for (s in chunk) {
                        val v = s.toInt()
                        sum += (v * v).toDouble()
                        val a = abs(v)
                        if (a > peak) peak = a
                    }
                    val rms = sqrt(sum / chunk.size)
                    if (peak > 0) RoomSense.feed(rms, TtsEngine.speaking, "wake")  // the room's sound, for the check before speaking
                    if (peak == 0) silentChunks += 1 else silentChunks = 0
                    if (silentChunks >= SILENT_CHUNKS_LIMIT) {
                        silentChunks = 0
                        Log.w(TAG, "microphone is being silenced; reopening it")
                        if (!WakeBus.appInForeground && !WakeBus.micBlocked) {
                            WakeBus.micBlocked = true   // the app restarts the microphone part when it is next opened
                            notifier.showSwitchOn()
                        }
                        closeRecorder()
                        Thread.sleep(1500)
                        continue
                    }
                    if (peak > 0 && WakeBus.micBlocked) WakeBus.micBlocked = false

                    // Barge-in while JARVIS talks: no wake-word judging of its own voice, only "did he start talking?"
                    if (talking) {
                        detector.reset()
                        prevScore = 0f
                        streak = 0
                        val since = TtsEngine.talkingSince
                        if (since == 0L) {
                            // Asked to speak but no sound yet: nothing to measure (its own first word must not count as him).
                            bargeSince = 0L
                            continue
                        }
                        if (since != bargeSince) {
                            bargeSince = since
                            bargeBase = 0.0
                            bargeBaseSlices = 0
                            bargeRun = 0
                            bargeRunPeak = 0.0
                            bargeLogged = false
                        }
                        val age = System.currentTimeMillis() - since
                        if (age < BARGE_BASELINE_MS) {
                            if (rms > bargeBase) bargeBase = rms
                            bargeBaseSlices += 1
                        } else if (bargeBaseSlices > 0) {
                            val tooLoud = bargeBase > BARGE_MAX_OWN
                            if (!bargeLogged) {
                                bargeLogged = true
                                Log.i(TAG, String.format("barge-in: own voice at the microphone %.0f; %s", bargeBase,
                                    if (tooLoud) "too loud to tell him apart, not judging this sentence" else "listening over it"))
                            }
                            // Its own voice still reaches the microphone loudly (the canceller is not working on this
                            // sentence): a louder sound proves nothing, so nothing is judged rather than cut itself off.
                            if (tooLoud) continue
                            val bar = maxOf(bargeBase * BARGE_OVER_BASE, BARGE_MIN_LEVEL)
                            if (rms > bar) {
                                bargeRun += 1
                                if (rms > bargeRunPeak) bargeRunPeak = rms
                            } else {
                                // A short loud stretch that ended was JARVIS's own louder word: the bar rises to it.
                                if (bargeRun > 0) bargeBase = maxOf(bargeBase, bargeRunPeak / BARGE_OVER_BASE)
                                bargeRun = 0
                                bargeRunPeak = 0.0
                            }
                            if (bargeRun >= BARGE_SLICES) {
                                Log.i(TAG, String.format("barge-in: level %.0f over %.0f; stopping the voice", rms, bar))
                                bargeRun = 0
                                bargeSince = 0L
                                closeRecorder()  // whoever listens next gets the microphone at once
                                bargeIn()
                            }
                        }
                        continue
                    }

                    // Bring quiet or distant speech up to a normal level before judging it (fast up, slow down).
                    envelope = if (rms > envelope) rms else envelope * 0.92 + rms * 0.08
                    val gain = if (envelope > NOISE_FLOOR) (TARGET_LEVEL / envelope).coerceIn(1.0, MAX_GAIN) else 1.0
                    val input = if (gain > 1.05) {
                        for (i in chunk.indices) {
                            val v = (chunk[i] * gain).toInt()
                            boosted[i] = (if (v > 32767) 32767 else if (v < -32768) -32768 else v).toShort()
                        }
                        boosted
                    } else chunk

                    val score = detector.process(input)

                    // Diagnostics: every 2 s, the loudest score, the sound level (0 = silence, ~3000 = speech) and the gain.
                    windowLevel += rms
                    windowGain += gain
                    windowChunks += 1
                    if (score > windowMax) windowMax = score
                    val now = System.currentTimeMillis()
                    if (now - lastReport >= 2000) {
                        Log.i(TAG, String.format("score max=%.3f level=%.0f gain=%.1f", windowMax, windowLevel / windowChunks, windowGain / windowChunks))
                        windowMax = 0f
                        windowLevel = 0.0
                        windowGain = 0.0
                        windowChunks = 0
                        lastReport = now
                    }

                    // A real "Hey JARVIS" lasts well over half a second, so it scores high on several 80 ms slices in a
                    // row: one very sure slice, two fairly sure, or three moderately sure ones. Never from amplified room
                    // noise: the sound itself (before the gain) must be at a speaking level.
                    streak = if (score >= STREAK_THRESHOLD) streak + 1 else 0
                    val speaking = envelope >= MIN_SPEECH_LEVEL
                    val heard = speaking && (score >= THRESHOLD || (score >= PAIR_THRESHOLD && prevScore >= PAIR_THRESHOLD)
                            || streak >= STREAK_SLICES)
                    val was = prevScore
                    val run = streak
                    prevScore = score
                    if (heard && now > cooldownUntil) {
                        cooldownUntil = now + 2500
                        prevScore = 0f
                        streak = 0
                        Log.i(TAG, String.format("%s detected (score %.3f, previous %.3f, streak %d, level %.0f, gain %.1f)",
                            phrase, score, was, run, envelope, gain))
                        WakeBus.countWake(this)
                        WakeBus.notePresent(this)  // he called: he is here
                        WakeBus.wakeKind = "word"
                        onWakeWord()
                    }
                }
            } catch (e: InterruptedException) {
                // switched off
            } catch (e: Throwable) {
                Log.e(TAG, "Listening stopped", e)
            } finally {
                closeRecorder()
                try {
                    if (wakeLock.isHeld) wakeLock.release()
                } catch (_: Throwable) {
                }
                detector.close()
            }
        }, "jarvis-wake").apply {
            priority = Thread.NORM_PRIORITY + 1
            start()
        }
    }

    /**
     * He started talking over JARVIS. The voice stops, and whoever was holding the conversation listens: the app
     * when it is open; the voice-only loop when it was speaking (even after a reply that was meant to be the last
     * word); and after a reminder said with the app closed, a fresh voice-only conversation with no greeting.
     */
    private fun bargeIn() {
        val l = loop
        when {
            WakeBus.listener != null -> {
                // The app's code is loaded (on screen or behind another app): it stops its own lines and listens.
                WakeBus.onBarge()   // first, so the app drops its queued sentences before it hears "stopped"
                TtsEngine.stop()
            }
            l?.active == true -> {
                l.bargedIn()
                TtsEngine.stop()    // runs the loop's "then": it listens now
            }
            else -> {
                TtsEngine.stop()    // a reminder's question (if any) starts the loop on it through onAsk
                Handler(Looper.getMainLooper()).post {
                    if (loop?.active == true || liveLoop?.active == true) return@post
                    if (LiveLoop.available(this)) {
                        val live = liveLoop ?: LiveLoop(this, notifier).also { liveLoop = it }
                        live.onFailed = {
                            if (ConversationLoop.available(this)) (loop ?: ConversationLoop(this, notifier).also { loop = it }).startListening()
                        }
                        live.startListening()
                    } else if (ConversationLoop.available(this)) {
                        (loop ?: ConversationLoop(this, notifier).also { loop = it }).startListening()
                    }
                }
            }
        }
    }

    private fun onWakeWord() {
        try {
            val tone = beep ?: ToneGenerator(AudioManager.STREAM_NOTIFICATION, 70).also { beep = it }
            tone.startTone(ToneGenerator.TONE_PROP_ACK, 180)
        } catch (_: Throwable) {
            beep = null  // the player died: make a new one next time
        }
        if (WakeBus.listener != null) {
            // The app's code is loaded (on screen, or behind another app): it runs the conversation on the live
            // line, the same way whether or not its screen is showing.
            WakeBus.onWake()
            return
        }
        // App closed (the phone restarted this service by itself): talk right here, voice only, on the live line;
        // the phone's own recogniser only if the line cannot open. The screen stays as it is.
        if (startLiveLoop()) return
        if (ConversationLoop.available(this)) {
            val l = loop ?: ConversationLoop(this, notifier).also { loop = it }
            l.start()
            return
        }
        // No speech recognition service on this phone: fall back to bringing the app up.
        openApp()
        // Xiaomi (MIUI) silently aborts pop-ups from the background unless its own switch is on.
        // If the app is still not in front after a moment: answer by voice and offer one tap to continue.
        Handler(Looper.getMainLooper()).postDelayed({
            if (!appInFront() && WakeBus.pendingWake) {
                Log.w(TAG, "App did not come to the front (MIUI background pop-up blocked?)")
                val address = WakeBus.prefs(this).getString(WakeBus.KEY_ADDRESS, "Sir") ?: "Sir"
                val sir = WakeBus.prefs(this).getString(WakeBus.KEY_ADDRESS_HI, address) ?: address
                TtsEngine.speak(TtsEngine.Request("wake-" + System.nanoTime(),
                    "जी $sir? ${WakeBus.assistantNameHi(this)} खोलने के लिए नोटिफ़िकेशन दबाइए।",
                    "Ji $address? Tap the notification to open ${WakeBus.assistantName(this)}.", "hi-IN", 0.95f))
                notifier.showWakeFallback(address)
            }
        }, 1500)
    }

    /** Bring the app up on the conversation (the app greets and listens when it comes to the front: pendingWake).
     *  False when Android refused to start it from the background. */
    private fun openApp(): Boolean {
        WakeBus.pendingWake = true
        val launch = packageManager.getLaunchIntentForPackage(packageName) ?: return false
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT)
        launch.putExtra(EXTRA_WAKE, true)
        return try {
            startActivity(launch)
            true
        } catch (e: Throwable) {
            Log.w(TAG, "Could not open the app from the background: ${e.message}")
            false
        }
    }

    /** The floating button (his ask, 26 Nov 2026): JARVIS opens on the conversation, listening, so he sees what was
     *  heard, the answer and any card. If the phone keeps the app from coming up (MIUI's pop-up switch), the
     *  conversation runs by voice right here instead, like "Hey JARVIS". */
    private fun onBubbleTap() {
        WakeBus.wakeKind = "tap"
        WakeBus.notePresent(this)  // he tapped: he is here
        if (!openApp()) {
            WakeBus.pendingWake = false
            onWakeWord()
            return
        }
        // Only when the phone really kept the app from coming up does the conversation run by voice here instead.
        // "Came up" is read from Android too: on a start from closed, the app's own word comes only once its code has
        // loaded, and a voice conversation started here meanwhile ran against the app's own (11 Dec 2026).
        Handler(Looper.getMainLooper()).postDelayed({
            if (!appInFront() && WakeBus.pendingWake) {
                Log.w(TAG, "App did not come to the front from the floating button: talking by voice instead")
                WakeBus.pendingWake = false
                onWakeWord()
            }
        }, 2000)
    }

    /** The JARVIS screen is in front: the app says so (WakeBus.appInForeground) or, while it is still starting and
     *  cannot say so yet, Android does: this process holds the top activity. (The service and the floating button
     *  alone never rank as "foreground" here; they are a foreground service and an overlay.) */
    private fun appInFront(): Boolean {
        if (WakeBus.appInForeground) return true
        return try {
            val info = ActivityManager.RunningAppProcessInfo()
            ActivityManager.getMyMemoryState(info)
            info.importance == ActivityManager.RunningAppProcessInfo.IMPORTANCE_FOREGROUND
        } catch (_: Throwable) {
            false
        }
    }

    /**
     * The closed-app conversation on the live line. Returns false when it is not possible on this phone right now;
     * when the line fails to open a moment later, the phone's recogniser takes over (or, for a question just asked,
     * the answer is simply waited for the old way).
     */
    private fun startLiveLoop(about: JSONObject? = null): Boolean {
        if (!LiveLoop.available(this)) return false
        val l = liveLoop ?: LiveLoop(this, notifier).also { liveLoop = it }
        if (l.active) return true
        l.onFailed = {
            if (ConversationLoop.available(this)) {
                val c = loop ?: ConversationLoop(this, notifier).also { loop = it }
                if (about != null) c.startAbout(about) else c.start()
            }
        }
        if (about != null) l.startAbout(about) else l.start()
        return true
    }

    /** A reminder or alert with a question was just spoken: open the voice-only conversation to take the answer. */
    private fun askAbout(about: JSONObject, waited: Long = 0L) {
        if (WakeBus.appInForeground) {
            // The JARVIS screen was in front as the line was said: it was just closing (or just opening). If it goes
            // within a few seconds, the strip takes the answer; if it stays, the app's own conversation does. (15 Dec
            // 2026 log: "जब आप दूर थे: 2 रिमाइंडर… क्या मैं बताऊँ?" said as he closed the app, and nobody listened.)
            if (waited < ASK_WAIT_MS) Handler(Looper.getMainLooper()).postDelayed({ askAbout(about, waited + 500L) }, 500L)
            else Log.i(TAG, "ask left to the app: its screen stayed in front")
            return
        }
        if (waited > 0L) Log.i(TAG, "the app left the screen ${waited} ms after the ask: the strip takes the answer")
        if (startLiveLoop(about)) return
        if (!ConversationLoop.available(this)) return
        val l = loop ?: ConversationLoop(this, notifier).also { loop = it }
        l.startAbout(about)
    }

    /** The app was swiped away from the recent apps: Xiaomi kills this service with it. Come back in a moment. */
    override fun onTaskRemoved(rootIntent: Intent?) {
        WatchdogReceiver.schedule(this, 4_000L)
        super.onTaskRemoved(rootIntent)
    }

    private fun startWatcher() {
        val thread = HandlerThread("jarvis-watch").apply { start() }
        watcherThread = thread
        val handler = Handler(thread.looper)
        val w = ReminderWatcher(this, notifier)
        w.onAsk = { about -> Handler(Looper.getMainLooper()).post { askAbout(about) } }
        watcher = w
        val task = object : Runnable {
            override fun run() {
                if (stopped) return
                val alive = try {
                    w.check()
                } catch (e: Throwable) {
                    Log.w(TAG, "reminder check failed: ${e.message}")
                    true
                }
                if (!alive) {
                    Log.w(TAG, "Background login expired; the app will set it up again when opened.")
                    handler.post { stopSelf() }
                    return
                }
                handler.postDelayed(this, WATCH_EVERY_MS)
            }
        }
        handler.postDelayed(task, 5_000)
    }

    override fun onDestroy() {
        stopped = true
        if (current === this) current = null
        WakeBus.stateListener = null
        try {
            unregisterReceiver(presentReceiver)
        } catch (_: Throwable) {
        }
        bubble?.hide()
        bubble = null
        WakeBus.running = false
        WakeBus.listening = false
        // Stopped by the phone (not by a sign-out): the alarm starts it again in a few minutes.
        if (WakeBus.prefs(this).getBoolean(WakeBus.KEY_ENABLED, false)) WatchdogReceiver.schedule(this)
        liveLoop?.destroy()
        liveLoop = null
        loop?.destroy()
        loop = null
        WalkieEngine.serviceListener = null
        WalkieEngine.stop()
        try {
            beep?.release()
        } catch (_: Throwable) {
        }
        beep = null
        audioThread?.interrupt()
        audioThread = null
        watcher?.close()
        watcher = null
        watcherThread?.quitSafely()
        watcherThread = null
        super.onDestroy()
    }

    companion object {
        private const val TAG = "JarvisWake"
        const val ACTION_STOP = "com.qtcinfotech.jarvis.wake.STOP"
        /** Talk to JARVIS now (the notification's button, also on the lock screen): the same as "Hey JARVIS". */
        const val ACTION_TALK = "com.qtcinfotech.jarvis.wake.TALK"
        /** The running service, so a live push (another service) can hand it a question to listen for. */
        @Volatile private var current: WakeService? = null

        fun askAbout(context: Context, about: JSONObject) {
            val service = current ?: return
            Handler(Looper.getMainLooper()).post { service.askAbout(about) }
        }
        const val EXTRA_WAKE = "jarvis_wake"
        const val EXTRA_NO_MIC = "jarvis_no_mic"
        /** The reminder / alert key of a tapped notification: the app opens straight on it and asks its question. */
        const val EXTRA_OPEN_KEY = "jarvis_open_key"
        // Barge-in: measure the phone's own voice for this long, then a sound this much louder, for this many
        // 80 ms slices in a row (and at least a speaking level), means he is talking over JARVIS.
        /** An ask said while the JARVIS screen was still in front: how long to wait for it to go before leaving it. */
        private const val ASK_WAIT_MS = 6_000L
        private const val BARGE_BASELINE_MS = 900L
        private const val BARGE_OVER_BASE = 2.5
        private const val BARGE_MIN_LEVEL = 700.0
        private const val BARGE_MAX_OWN = 1400.0    // its own voice louder than this at the microphone: do not judge
        private const val BARGE_SLICES = 4
        private const val THRESHOLD = 0.7f          // one slice this sure is enough
        private const val PAIR_THRESHOLD = 0.45f    // or two slices in a row this sure
        private const val STREAK_THRESHOLD = 0.35f  // or STREAK_SLICES in a row this sure
        private const val STREAK_SLICES = 3
        // The sound itself (before the gain) must be at least this, or nobody is speaking: hiss boosted to a "speech"
        // level never counts. Set low for now; the detection log prints the level, so it can be raised from evidence.
        private const val MIN_SPEECH_LEVEL = 300.0
        private const val TARGET_LEVEL = 3000.0     // the loudness normal speech near the phone has
        private const val NOISE_FLOOR = 110.0       // below this it is room noise: never amplified
        private const val MAX_GAIN = 3.0            // quiet speech is helped a little; hiss is never turned into "speech"
        private const val SILENT_CHUNKS_LIMIT = 75  // 6 s of pure zeros
        private const val WATCH_EVERY_MS = 15_000L  // a message reaches a closed app within seconds even if a push is lost

        /** (Re)start the service; it reads the saved settings and switches the microphone part on or off to match. */
        fun start(context: Context, withMicrophone: Boolean = true) {
            val intent = Intent(context, WakeService::class.java)
            if (!withMicrophone) intent.putExtra(EXTRA_NO_MIC, true)
            ContextCompat.startForegroundService(context, intent)
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, WakeService::class.java))
        }
    }
}
