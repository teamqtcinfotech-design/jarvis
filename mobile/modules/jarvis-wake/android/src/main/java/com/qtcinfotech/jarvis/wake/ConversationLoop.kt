package com.qtcinfotech.jarvis.wake

import android.app.KeyguardManager
import android.content.Context
import android.content.Intent
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.util.Log
import org.json.JSONObject
import java.util.concurrent.Executors
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.sqrt

/**
 * The voice-only conversation that runs when "Hey JARVIS" is heard while the app is closed (phone locked or not):
 *
 *   greet -> listen -> send what he said to the server (which thinks AND does the work) -> speak the reply
 *   -> listen again ... until he says "bas" / "stop", or stays quiet.
 *
 * The screen never has to come up. The server keeps the conversation memory; this class only hears and speaks.
 */
class ConversationLoop(private val context: Context, private val notifier: WakeNotifier) {
    private val main = Handler(Looper.getMainLooper())
    private val net = Executors.newSingleThreadExecutor()
    private var recognizer: SpeechRecognizer? = null
    @Volatile var active = false
        private set
    private var silenceRounds = 0
    private var retries = 0
    /** JARVIS asked something (or was just woken) and is waiting; false after a plain answer or "saved". */
    private var patient = true
    /** He has said something real in this conversation. Until then a quiet room ends it silently (a false wake). */
    private var heardAnything = false
    /** This conversation began with a tap (the floating button, the Talk button), not "Hey JARVIS": he meant it, so a
     *  small word after the greeting is answered, never taken for a false wake. */
    private var byTap = false
    /** Changes every time listening starts or ends, so a late safety timer knows it is out of date. */
    private var listenRound = 0
    /** He talked over the reply (the service stopped the voice): listen when it ends, whatever the reply was. */
    @Volatile private var barged = false
    private val prefs = WakeBus.prefs(context)
    private val address: String get() = prefs.getString(WakeBus.KEY_ADDRESS, "Sir") ?: "Sir"
    /** The same word in Devanagari ("सर", "मैम") for the Hindi lines. */
    private val addressHi: String get() = prefs.getString(WakeBus.KEY_ADDRESS_HI, address) ?: address
    private val isMd: Boolean get() = prefs.getBoolean(WakeBus.KEY_IS_MD, address == "Sir")
    /** The phone voice for English lines (the app's "JARVIS voice" setting); Hindi lines always use the Hindi voice. */
    private val accent: String get() = prefs.getString(WakeBus.KEY_VOICE_ACCENT, "hi-IN") ?: "hi-IN"
    /** The language JARVIS is speaking to him: the server says so with every reply; before the first, the app's last word. */
    private var replyLang: String = prefs.getString(WakeBus.KEY_REPLY_LANG, "en") ?: "en"
    private val overlay = OverlayOrb(context, onPause = { main.post { if (paused) resume() else pause() } }, onMic = { main.post { micTap() } }) { end() }
    /** The recogniser is taking his words right now (between startListening and its result or error). */
    @Volatile private var hearing = false
    /** His words are with the server and its reply has not come yet. */
    @Volatile private var thinking = false
    /** This service's own microphone, handed to the recogniser while the app is closed (see MicFeed). */
    private var feed: MicFeed? = null
    /** The round being heard runs on the handed-over sound: its recogniser is thrown away when the round ends. */
    private var fedRound = false
    /** What the recogniser has heard so far in this round (its live words); shown on the strip as he speaks. */
    private var partialText = ""

    /** The Mic on the strip (14 Dec 2026, his ask): after a pause it carries on; while JARVIS speaks it stops him and
     *  listens; while nothing is being heard (the round ended quiet) it listens again. Already listening: nothing. */
    private fun micTap() {
        if (!active) return
        if (paused) {
            resume()
            return
        }
        silenceRounds = 0
        retries = 0
        patient = true
        if (speakingNow) {
            barged = true  // the line's "then" listens, whatever the reply was
            TtsEngine.stop()
            return
        }
        if (!hearing && !thinking) listen()
    }
    // Pause (his ask, 11 Dec 2026): nothing heard or said until "Carry on"; where it was is kept (see Resume.kt).
    @Volatile private var paused = false
    private var pausedAt = 0L
    private var pauseToken = 0
    private var rest = ""
    private var restLang = "hi-IN"
    private var asked = ""
    /** The line being spoken right now (for the rest of it after a pause), and his last sentence (the recap's topic). */
    private var speakingText = ""
    private var speakingLang = "hi-IN"
    private var speakingSince = 0L
    private var speakingNow = false
    private var lastSay = ""
    private var lastHeard = ""

    private fun freshPause() {
        paused = false
        pauseToken += 1
        rest = ""
        asked = ""
        lastSay = ""
        lastHeard = ""
        speakingNow = false
    }

    fun start() {
        if (active) return
        active = true
        freshPause()
        WakeBus.inConversation = true
        silenceRounds = 0
        retries = 0
        patient = true
        heardAnything = false
        byTap = WakeBus.wakeKind == "tap"
        overlay.show("…", "thinking")
        main.post {
            ensureRecognizer()
            send("", "wake")
        }
    }

    /**
     * A reminder or an alert was just spoken with its question ("Done, or remind you later?"): no greeting, just
     * listen for the answer. The server is told what was asked, so "ho gaya" / "baad mein" / "haan" land on it.
     */
    fun startAbout(about: JSONObject) {
        if (active) return
        active = true
        freshPause()
        WakeBus.inConversation = true
        silenceRounds = 0
        retries = 0
        patient = true
        heardAnything = true  // a quiet room after a question is "no answer", not a false wake
        byTap = false
        overlay.show(about.optString("question").ifEmpty { "…" }, "listening")
        main.post {
            ensureRecognizer()
            send("", "ask", about)
        }
    }

    /** He talked over a reminder said with the app closed: no greeting, just listen to what he has to say. */
    fun startListening() {
        if (active) return
        active = true
        freshPause()
        WakeBus.inConversation = true
        silenceRounds = 0
        retries = 0
        patient = true
        heardAnything = false  // a stray sound that stopped the voice, then quiet: close without a word
        byTap = false
        overlay.show("…", "listening")
        main.post {
            ensureRecognizer()
            listen()
        }
    }

    /** Called by the service just before it stops the voice he talked over. */
    fun bargedIn() {
        barged = true
        patient = true
    }

    /** Pause: the recogniser and the voice stop where they are, "Hey JARVIS" stays off, and where it was is kept.
     *  Nobody back within Resume.PAUSE_MAX_MS: the conversation ends, so "Hey JARVIS" listens again. */
    private fun pause() {
        if (!active || paused) return
        paused = true
        pausedAt = System.currentTimeMillis()
        rest = if (speakingNow && speakingText.isNotBlank()) Resume.restAfter(speakingText, pausedAt - speakingSince) else ""
        restLang = speakingLang
        asked = if (rest.isEmpty() && patient && lastSay.trim().endsWith("?")) lastSay.trim() else ""
        listenRound += 1  // the safety timer of the round being heard is void
        roundOver(cancel = true)
        if (speakingNow) TtsEngine.stop()  // its "done" is not the end of the line while paused (speakThen)
        speakingNow = false
        overlay.paused(true)
        notifier.showConversation("Paused")
        val token = ++pauseToken
        main.postDelayed({ if (paused && token == pauseToken) end() }, Resume.PAUSE_MAX_MS)
    }

    /** Carry on: what was left is said first (after a long pause, "wahin se chalein?"), then it listens. */
    private fun resume() {
        if (!active || !paused) return
        paused = false
        pauseToken += 1
        overlay.paused(false)
        val hindi = replyLang == "hi"
        val (line, lang) = when {
            lastHeard.isNotEmpty() && System.currentTimeMillis() - pausedAt > Resume.RECAP_AFTER_MS ->
                Resume.recap(lastHeard, hindi) to (if (hindi) "hi-IN" else accent)
            rest.isNotEmpty() -> rest to restLang
            asked.isNotEmpty() -> asked to (if (Resume.isHindi(asked)) "hi-IN" else accent)
            else -> "" to accent
        }
        rest = ""
        asked = ""
        silenceRounds = 0
        retries = 0
        patient = true
        overlay.show(line.ifEmpty { "…" }, if (line.isEmpty()) "listening" else "speaking")
        notifier.showConversation(if (line.isEmpty()) "Listening…" else "JARVIS: $line")
        speakThen(line, null, lang) { listen() }
    }

    fun end() {
        if (!active) return
        active = false
        paused = false
        pauseToken += 1
        WakeBus.inConversation = false  // "Hey JARVIS" listens again from this moment
        overlay.hide()
        main.post {
            listenRound += 1
            roundOver(cancel = true)
            thinking = false
            notifier.restoreServiceNotification()
        }
    }

    /**
     * The round being heard is over (answered, failed, paused or closed): the microphone is let go, and a recogniser
     * that ran on the handed-over sound is thrown away so the next round gets a fresh one. 14 Dec 2026, his phone's
     * log: after one such session the recogniser said "not connected" and Google's answers never reached JARVIS
     * again ("haan batao" heard three times, the strip still on Listening); a fresh recogniser worked every time.
     */
    private fun roundOver(cancel: Boolean) {
        hearing = false
        if (fedRound) {
            fedRound = false
            dropRecognizer()
        } else if (cancel) {
            try {
                recognizer?.cancel()
            } catch (_: Throwable) {
            }
        }
        stopFeed()
    }

    private fun dropRecognizer() {
        try {
            recognizer?.destroy()
        } catch (_: Throwable) {
        }
        recognizer = null
    }

    fun destroy() {
        end()
        main.post {
            try {
                recognizer?.destroy()
            } catch (_: Throwable) {
            }
            recognizer = null
        }
    }

    // ------------------------------------------------------------------ server
    private fun send(text: String, event: String = "", about: JSONObject? = null) {
        if (!active) return
        notifier.showConversation(if (text.isEmpty()) "Listening…" else "You: $text")
        overlay.update(if (text.isEmpty()) null else "“$text”", "thinking")
        thinking = true
        net.execute {
            val km = context.getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager
            val locked = km.isKeyguardLocked
            val body = JSONObject()
                .put("text", text)
                .put("event", event)
                .put("locked", locked)
                .put("private_ok", !locked || prefs.getBoolean(WakeBus.KEY_SPEAK_LOCKED, false))
            if (about != null) body.put("about", about)
            val resp = Api.post(context, "/assistant/turn/", body)
            main.post { handle(resp) }
        }
    }

    private fun handle(resp: JSONObject?) {
        thinking = false
        if (!active) return
        if (paused) {
            // Paused while the server worked: its line was never said; carrying on says it whole.
            if (resp != null) {
                val say = resp.optString("say", resp.optString("show")).trim()
                if (say.isNotEmpty()) {
                    val hindi = resp.optString("say_lang") == "hi"
                    replyLang = if (hindi) "hi" else "en"
                    rest = say
                    restLang = if (hindi) "hi-IN" else accent
                    asked = ""
                    lastSay = say
                }
            }
            return
        }
        if (resp == null) {
            sayOwn("Sorry $address, I couldn't reach the server.", "माफ़ कीजिए $addressHi, सर्वर से संपर्क नहीं हो पाया।") { end() }
            return
        }
        val show = resp.optString("show")
        val say = resp.optString("say", show)
        val hindi = resp.optString("say_lang") == "hi"
        replyLang = if (hindi) "hi" else "en"
        val lang = if (hindi) "hi-IN" else accent  // the Hindi voice for Hindi lines; the chosen accent for English ones
        val listen = resp.optBoolean("listen", true)
        // After a plain answer or a "saved", one short listen for a follow-up is enough; then the microphone goes
        // straight back to "Hey JARVIS". Only a question that is waiting for him gets the longer wait.
        patient = resp.optString("action") !in RESTFUL
        if (show.isNotBlank()) {
            notifier.showConversation("JARVIS: $show")
            overlay.update(show, "speaking")
        }
        lastSay = say
        speakThen(say, resp.optString("fallback", show), lang) {
            val overTalked = barged
            barged = false
            if (active && (listen || overTalked)) listen() else end()
        }
    }

    private fun speakThen(text: String, fallback: String?, lang: String, onDone: () -> Unit) {
        if (text.isBlank()) {
            onDone()
            return
        }
        speakingText = text
        speakingLang = lang
        speakingSince = System.currentTimeMillis()
        speakingNow = true
        TtsEngine.speakThen(TtsEngine.Request("conv-" + System.nanoTime(), text, fallback, lang, 0.95f)) {
            main.post {
                speakingNow = false
                if (!paused) onDone()  // a line stopped by Pause does not go on to listen
            }
        }
    }

    /** One of the few lines this loop builds itself, in the language JARVIS is speaking to him right now. */
    private fun sayOwn(en: String, hi: String, onDone: () -> Unit) {
        if (replyLang == "hi") speakThen(hi, en, "hi-IN", onDone) else speakThen(en, null, accent, onDone)
    }

    // ------------------------------------------------------------------ hearing
    private fun ensureRecognizer() {
        if (recognizer != null) return
        recognizer = SpeechRecognizer.createSpeechRecognizer(context).apply { setRecognitionListener(listener) }
    }

    private fun listen(waited: Int = 0) {
        if (!active || paused) return
        main.post {
            if (!active || paused) return@post
            // The wake-word service keeps the microphone while JARVIS talks (for barge-in); let it go first.
            if (WakeBus.micHeld && waited < 400) {
                main.postDelayed({ listen(waited + 40) }, 40)
                return@post
            }
            ensureRecognizer()
            notifier.showConversation("Listening…")
            overlay.update(null, "listening")
            stopFeed()
            val fed = openFeed()
            fedRound = fed != null
            partialText = ""
            Log.i(TAG, "listening (${if (fed != null) "own microphone handed over" else "recogniser's microphone"})")
            try {
                recognizer?.startListening(intent(fed))
                hearing = true
            } catch (e: Throwable) {
                Log.w(TAG, "startListening failed: ${e.message}")
                roundOver(cancel = false)
                end()
                return@post
            }
            armSafetyTimer(LISTEN_TIMEOUT_MS)
        }
    }

    /** This service's microphone for the recogniser (Android 13+), or null for the recogniser's own (older phones, or
     *  the microphone could not be opened). */
    private fun openFeed(): MicFeed? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return null
        return try {
            MicFeed { overlay.level(it) }.also { feed = it }
        } catch (e: Throwable) {
            Log.w(TAG, "own microphone for the recogniser not available (${e.message}); the recogniser opens its own")
            null
        }
    }

    private fun stopFeed() {
        val f = feed ?: return
        feed = null
        f.stop()
    }

    /**
     * Android's speech service sometimes never answers (it was killed, or never got the microphone). Without a
     * timer the conversation would wait for ever and "Hey JARVIS" would stay deaf. Each call replaces the last.
     */
    private fun armSafetyTimer(ms: Long) {
        val round = ++listenRound
        main.postDelayed({
            if (active && round == listenRound) {
                Log.w(TAG, "speech service did not answer; giving the microphone back")
                roundOver(cancel = false)
                dropRecognizer()  // a fresh one next time
                end()
            }
        }, ms)
    }

    private fun intent(fed: MicFeed? = null): Intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
        if (fed != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            // The words come from this service's microphone, not from the recogniser opening its own (see MicFeed).
            putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE, fed.readSide)
            putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE_CHANNEL_COUNT, 1)
            putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE_ENCODING, AudioFormat.ENCODING_PCM_16BIT)
            putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE_SAMPLING_RATE, MicFeed.RATE)
            // The phone's own (offline) recogniser only. 15 Dec 2026 log: with the sound handed over, Google ran both;
            // the offline one caught his words every round, the online one often answered "no speech", and that empty
            // answer is what came back, so JARVIS asked "Himanshu?" again and again.
            putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true)
            // Answers as segments, the way the app's own chat recogniser gets them (expo-speech-recognition). Without
            // this, Google's service runs the handed-over sound as one long "ambient" session and keeps the answer to
            // itself (15 Dec 2026 log, 09:14: "haa batao" recognised twice, "#onResults withSpeech: true" inside
            // Google, nothing ever reached JARVIS, the strip on Listening until Close).
            putExtra(RecognizerIntent.EXTRA_SEGMENTED_SESSION, RecognizerIntent.EXTRA_AUDIO_SOURCE)
        }
        putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
        // The app's listening setting: Indian English (understands Hinglish too), or Hindi for pure-Hindi speakers.
        putExtra(RecognizerIntent.EXTRA_LANGUAGE, prefs.getString(WakeBus.KEY_LISTEN_LANG, "en-IN") ?: "en-IN")
        putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, context.packageName)
        putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
        // His words as he speaks, when the sound is handed over: shown on the strip, and the answer if the recogniser
        // never sends its own (see onEndOfSpeech).
        putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, fed != null)
        putExtra("android.speech.extras.SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS", 1200L)
        putExtra("android.speech.extras.SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS", 1200L)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            // Names it should expect: JARVIS, the two of them, the staff and the contacts (so "Mansi" is not "Mercy").
            val names = linkedSetOf("JARVIS", "Jarvis", WakeBus.assistantName(context), address)
            prefs.getString(WakeBus.KEY_PA_NAME, null)?.takeIf { it.isNotBlank() }?.let { names.add(it) }
            prefs.getString(WakeBus.KEY_HINTS, null)?.split("\n")?.map { it.trim() }?.filter { it.isNotEmpty() }?.let { names.addAll(it) }
            putStringArrayListExtra(RecognizerIntent.EXTRA_BIASING_STRINGS, ArrayList(names.take(60)))
        }
    }

    private val listener = object : RecognitionListener {
        override fun onReadyForSpeech(params: Bundle?) {}
        override fun onBeginningOfSpeech() {
            if (active) armSafetyTimer(SPEECH_TIMEOUT_MS)  // he is talking: give a long sentence its time
        }
        override fun onRmsChanged(rmsdB: Float) {
            if (feed == null) overlay.level(rmsdB)  // the waves on screen move with his voice (MicFeed sets it when it feeds)
        }
        override fun onBufferReceived(buffer: ByteArray?) {}
        // He stopped speaking. With the sound handed over, Google's service keeps its session open and holds an answer
        // its offline recogniser made (15 Dec 2026 log: "haa batao" recognised at 09:16:03, never sent, the strip on
        // Listening until Close). So it is told to finish now, which sends the answer; if nothing comes within
        // ANSWER_WAIT_MS, the words already heard as he spoke are the answer.
        // The segment normally comes on its own within a moment; only if it does not is the recogniser told to finish.
        // (He starts talking again meanwhile: onBeginningOfSpeech moves the round on and this wait is void.)
        override fun onEndOfSpeech() {
            Log.i(TAG, "end of speech")
            if (!fedRound || !hearing) return
            val round = listenRound
            main.postDelayed({
                if (!(active && hearing && round == listenRound)) return@postDelayed
                Log.i(TAG, "no segment yet; asking the recogniser to finish")
                try {
                    recognizer?.stopListening()
                } catch (_: Throwable) {
                }
                main.postDelayed({
                    if (active && hearing && round == listenRound) {
                        Log.i(TAG, "no answer from the recogniser; taking the ${partialText.length} letters heard as he spoke")
                        heardRound(Bundle().apply {
                            putStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION, arrayListOf(partialText))
                        })
                    }
                }, ANSWER_WAIT_MS)
            }, SEGMENT_WAIT_MS)
        }

        override fun onPartialResults(partialResults: Bundle?) {
            if (!hearing) return
            val words = partialResults?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()?.trim().orEmpty()
            if (words.isEmpty()) return
            if (partialText.isEmpty()) Log.i(TAG, "live words arriving")
            partialText = words
            overlay.update("“$words”", "listening")  // his words on the strip as he speaks, as in the chat
        }
        override fun onEvent(eventType: Int, params: Bundle?) {}

        override fun onResults(results: Bundle?) {
            Log.i(TAG, "answer from the recogniser (${if (hearing) "taken" else "round already over"})")
            heardRound(results)
        }

        // With the sound handed over (MicFeed), the session is a segmented one (see intent): each stretch of speech
        // comes as a segment. The first segment with words is the round's answer: the round's recogniser is thrown
        // away there, which ends its session. An empty segment (a cough, the room) is not an answer: keep listening.
        override fun onSegmentResults(segmentResults: Bundle) {
            val words = segmentResults.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()?.trim().orEmpty()
            Log.i(TAG, "segment from the recogniser: ${words.length} letters (${if (hearing) "this round" else "round already over"})")
            if (words.isEmpty() && partialText.isEmpty()) return
            heardRound(segmentResults)
        }

        override fun onEndOfSegmentedSession() {
            Log.i(TAG, "recogniser session ended")
            heardRound(null)  // still waiting: the session ended with nothing said, a quiet round
        }

        fun heardRound(results: Bundle?) {
            if (!hearing) return  // this round's answer was already taken, or the round was stopped
            listenRound += 1  // answered: the safety timer for this round is void
            roundOver(cancel = false)
            if (!active || paused) return
            // The recogniser's answer; an empty one after live words were heard (it can finish empty) is those words.
            val heard = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()?.trim().orEmpty()
                .ifEmpty { partialText }
            Log.i(TAG, "round over: ${heard.length} letters")
            if (heard.isEmpty()) {
                silence()
                return
            }
            silenceRounds = 0
            retries = 0
            Log.i(TAG, "heard: $heard")
            // He said "Hey JARVIS" while JARVIS was already listening: that is a call, not an instruction.
            val text = WAKE_PHRASE.replaceFirst(heard, "").trim()
            if (text.isEmpty()) {
                patient = true
                speakThen(if (isMd) "जी $addressHi?" else "जी?", "Ji $address?", "hi-IN") { listen() }
                return
            }
            // One or two small words right after the greeting. A greeting back ("hello") or a call he made by tapping
            // is him: answer and keep listening for what he wants (11 Dec 2026, his report: "I say hello, it stops").
            // Only after "Hey JARVIS", which the room can set off, is a stray "okay" / "haan" a false wake.
            if (!heardAnything && isFiller(text) && (byTap || isGreeting(text))) {
                patient = true
                sayOwn("Yes $address, tell me.", if (isMd) "जी $addressHi, बताइए।" else "जी, बताइए।") { listen() }
                return
            }
            if (!heardAnything && isFiller(text)) {
                Log.i(TAG, "only a stray word after the wake; closing quietly")
                WakeBus.countEmptyWake(context)
                end()
                return
            }
            heardAnything = true
            WakeBus.notePresent(context)  // he spoke to JARVIS: he is here
            lastHeard = text
            send(text)
        }

        override fun onError(error: Int) {
            Log.i(TAG, "recogniser error $error${if (hearing) "" else " (round already over, ignored)"}")
            if (!hearing) return  // a late word from a round already over (or a recogniser thrown away)
            listenRound += 1
            roundOver(cancel = false)
            if (!active || paused) return
            when (error) {
                SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> silence()
                SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> end()
                SpeechRecognizer.ERROR_RECOGNIZER_BUSY, SpeechRecognizer.ERROR_CLIENT -> {
                    if (retries++ < 3) main.postDelayed({ listen() }, 400) else end()
                }
                else -> {
                    Log.w(TAG, "recognizer error $error")
                    if (retries++ < 2) main.postDelayed({ listen() }, 600)
                    else sayOwn("Sorry $address, I can't hear right now. Please try again in a moment.",
                        "माफ़ कीजिए $addressHi, अभी सुन नहीं पा रहा। थोड़ी देर में फिर कोशिश कीजिए।") { end() }
                }
            }
        }
    }

    /**
     * He said nothing. After a plain answer: rest at once, so "Hey JARVIS" is listening again within a second.
     * While a question is waiting for him: listen once more, ask "Sir?" once, listen, then rest.
     */
    private fun silence() {
        if (!active) return
        silenceRounds += 1
        when {
            !patient -> end()
            // Woken, greeted, and nothing said: most likely a false wake. Two quiet rounds, then close without a word.
            !heardAnything -> if (silenceRounds < 2) listen() else {
                if (!byTap) WakeBus.countEmptyWake(context)  // a tap with nothing said is not a false "Hey JARVIS"
                end()
            }
            silenceRounds < 2 -> listen()
            silenceRounds == 2 -> speakThen(if (isMd) "$addressHi?" else "$address?", "$address?", "hi-IN") { listen() }
            else -> end()
        }
    }

    /** One or two words that carry no instruction ("okay", "haan ji", "hmm"). */
    private fun isFiller(text: String): Boolean {
        val words = text.lowercase().replace(Regex("[^\\p{L}\\p{N} ]"), " ").split(Regex("\\s+")).filter { it.isNotBlank() }
        return words.isNotEmpty() && words.size <= 2 && words.all { it in FILLER }
    }

    /** "Hello", "hi", "hey": he is greeting JARVIS back, never a sound from the room. */
    private fun isGreeting(text: String): Boolean =
        text.lowercase().replace(Regex("[^\\p{L}\\p{N} ]"), " ").split(Regex("\\s+")).any { it in GREETINGS }

    /**
     * This service's own microphone, handed to the phone's speech recogniser through a pipe (Android 13's
     * EXTRA_AUDIO_SOURCE). 14 Dec 2026, his report: with the app closed an alert asked "क्या मैं बताऊँ?", the strip
     * said Listening, and nothing he said was ever heard. With the app closed the recogniser, opening the microphone
     * itself, gets silence on his Xiaomi (21 Nov: "no speech" 7 times out of 7 while this service heard him clearly).
     * The foreground service may use the microphone, so it records and passes the sound on. The waves follow it.
     * One feed per listening round: made just before startListening, stopped when the round ends.
     */
    private class MicFeed(private val onLevel: (Float) -> Unit) {
        private val pipe: Array<ParcelFileDescriptor> = ParcelFileDescriptor.createPipe()
        /** The end the recogniser reads from; it goes with the intent. */
        val readSide: ParcelFileDescriptor get() = pipe[0]
        private val out = ParcelFileDescriptor.AutoCloseOutputStream(pipe[1])
        private val record: AudioRecord = openRecord()
        @Volatile private var running = true
        private val pump = Thread({ pumpLoop() }, "jarvis-mic-feed").apply { start() }

        /** Opened and recording, or it throws (and leaves nothing open behind it). */
        private fun openRecord(): AudioRecord {
            var rec: AudioRecord? = null
            try {
                val minBuf = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
                rec = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT, maxOf(minBuf, CHUNK * 2 * 8))
                check(rec.state == AudioRecord.STATE_INITIALIZED) { "microphone did not open" }
                rec.startRecording()
                check(rec.recordingState == AudioRecord.RECORDSTATE_RECORDING) { "microphone did not start" }
                return rec
            } catch (e: Throwable) {
                try {
                    rec?.release()
                } catch (_: Throwable) {
                }
                closeQuietly(out)
                closeQuietly(pipe[0])
                throw e
            }
        }

        private fun pumpLoop() {
            val chunk = ShortArray(CHUNK)
            val bytes = ByteArray(CHUNK * 2)
            try {
                while (running) {
                    val n = record.read(chunk, 0, chunk.size)
                    if (n < 0) break  // the microphone went away: the recogniser sees the end of the sound
                    if (n == 0) continue
                    var sum = 0.0
                    for (i in 0 until n) {
                        val s = chunk[i].toInt()
                        sum += (s * s).toDouble()
                        bytes[2 * i] = (s and 0xff).toByte()          // 16-bit little-endian, as the recogniser expects
                        bytes[2 * i + 1] = ((s shr 8) and 0xff).toByte()
                    }
                    out.write(bytes, 0, n * 2)
                    // About -2 when quiet to 10 when loud, the same scale as the recogniser's own level.
                    onLevel((20.0 * log10(max(1.0, sqrt(sum / n)) / 300.0)).toFloat())
                }
            } catch (_: Throwable) {
                // The recogniser closed its end, or stop() closed ours: this round's sound is over.
            } finally {
                try {
                    record.stop()
                } catch (_: Throwable) {
                }
                try {
                    record.release()
                } catch (_: Throwable) {
                }
                closeQuietly(out)
            }
        }

        /** The round is over: the microphone is let go (so "Hey JARVIS" can have it again) and the pipe is closed. */
        fun stop() {
            running = false
            closeQuietly(out)  // a write waiting on a full pipe ends at once
            closeQuietly(pipe[0])
            try {
                pump.join(250)
            } catch (_: InterruptedException) {
            }
        }

        private fun closeQuietly(c: java.io.Closeable) {
            try {
                c.close()
            } catch (_: Throwable) {
            }
        }

        companion object {
            const val RATE = 16_000
            private const val CHUNK = 640  // 40 ms
        }
    }

    companion object {
        private const val TAG = "JarvisWake"
        private const val LISTEN_TIMEOUT_MS = 15_000L   // nothing heard and no word from the speech service
        private const val SPEECH_TIMEOUT_MS = 30_000L   // he started talking: the longest one sentence may take
        private const val SEGMENT_WAIT_MS = 1_500L      // he stopped talking: how long the segment may take by itself
        private const val ANSWER_WAIT_MS = 2_000L       // then, told to finish: how long the recogniser's answer may take
        /** Replies after which nothing is being asked of him. */
        private val RESTFUL = setOf("answer", "saved", "setting_applied", "dismiss", "briefing", "read_missed", "snoozed")
        /** Words the room says on its own; never an instruction when they are all that was heard after a wake. */
        private val FILLER = setOf("ok", "okay", "k", "haan", "ha", "han", "hmm", "hm", "mm", "yes", "no", "nah", "hello", "hi", "hey",
            "achha", "accha", "acha", "theek", "thik", "hai", "ji", "kya", "what", "oh", "ah", "um", "uh", "yeah", "yep", "huh", "so",
            "ok ok", "ठीक", "हाँ", "हां", "जी", "अच्छा", "क्या", "हैं", "है", "नहीं")
        private val GREETINGS = setOf("hello", "helo", "hi", "hii", "hey", "हेलो", "हैलो", "हाय")
        /** The wake phrase as the phone's speech recogniser tends to write it, at the start of what was heard: every
         *  word the phone can listen for (Hey JARVIS, Hey Billy, Hey Honey, OK Boss, Alfred, Computer, Hey Luna). */
        private val WAKE_PHRASE = Regex(
            "^\\s*(?:(?:hey|hi|hello|ok|okay|he|hay|hai|a|oh|हे|हाय|हेलो|ओके)[\\s,]+)?"
                + "(?:jarvis|jarwis|jarvish|jervis|jarves|javis|jarbis|जार्विस|जारविस|billy|billie|bili|बिली|honey|hunny|हनी|boss|बॉस"
                + "|alfred|अल्फ्रेड|computer|कंप्यूटर|luna|लूना)[\\s,.!?]*",
            RegexOption.IGNORE_CASE,
        )
        fun available(context: Context): Boolean = SpeechRecognizer.isRecognitionAvailable(context)
    }
}
