package com.qtcinfotech.jarvis.wake

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.AutomaticGainControl
import android.media.audiofx.NoiseSuppressor
import android.os.Build
import android.os.SystemClock
import android.util.Base64
import android.util.Log
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.ConcurrentLinkedDeque
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.TimeUnit
import kotlin.math.sqrt

/**
 * The live voice line (see backend/core/livevoice.py): one open line from this phone to Grok's realtime voice model,
 * which is JARVIS's ears and mouth. The microphone streams up as the person talks; the model's voice streams down
 * and plays as it arrives. When the model fills a form (a tool call), the app is told and answers through
 * [toolResult] after the JARVIS server has done the work; the model then reads the server's line back.
 *
 *  - Opened with a short-lived token the server made (the API key never reaches the phone).
 *  - Barge-in: talking over JARVIS stops the voice at once (the model is told to cancel). To keep the phone's own
 *    voice from being heard as the person, the microphone is sent up while JARVIS speaks only when it is clearly
 *    louder than the echo.
 *  - Closes by itself after a quiet while (the line is billed per minute) and before the token runs out.
 *
 * Events go to the app through [listener] ("state", "heard", "said", "tool", "speaking", "usage", "error").
 */
object LiveVoice {
    private const val TAG = "JarvisLive"
    private const val FRAME_MS = 100
    private const val DEFAULT_RATE = 24000

    @Volatile var listener: ((String, JSONObject) -> Unit)? = null
    /** The closed-app conversation (LiveLoop) runs the line itself: while it is set, the app is not told. */
    @Volatile var nativeHandler: ((String, JSONObject) -> Unit)? = null
    @Volatile var open = false
    @Volatile var speaking = false

    private var context: Context? = null
    private var client: OkHttpClient? = null
    @Volatile private var ws: WebSocket? = null
    @Volatile private var generation = 0
    private var rate = DEFAULT_RATE
    private var inRate = DEFAULT_RATE
    private var bargeIn = true
    private var bargeLevel = 1200
    private var idleMs = 45_000L
    private var maxMs = 14 * 60_000L
    private var greeting = ""
    // The phone asks for every response itself (28 Nov 2026): the session never answers by itself; a committed turn
    // gets a tool-only response (forced into routeTool when one is named), the server's line a speech-only one.
    private var manualTurns = false
    private var routeTool = ""
    @Volatile private var routing = false   // a tool-only response is out and has not produced its tool call yet

    private const val ROUTE_INSTRUCTIONS = "Call the tool now with the speaker's words exactly as heard (said = the whole " +
        "sentence). Do not answer and do not speak: this response is the tool call only."
    // Every line the server gives the phone to say is spoken OUT OF BAND (28 Nov 2026): the response sees only the text,
    // never the conversation, so the voice model cannot answer the speaker's question itself or add to the server's answer
    // (asked for an on-it line with the question still open, it answered it: "I can't show you the list").
    // The server sends the style every given line is spoken with (speakInstructions, 30 Nov 2026); this stands in for an
    // older server.
    private const val SPEAK_INSTRUCTIONS = "You are JARVIS, the personal assistant of an Indian executive, speaking to him. The user " +
        "message is one line to be said aloud: say it exactly as written, word for word, in the language and script it is written in " +
        "(Devanagari as natural spoken Hindi with a Delhi accent, Roman Hinglish as Hinglish, English as Indian English). Sound like a " +
        "warm, composed person talking, never like a machine: natural rhythm, a short breath at commas, numbers and times the way " +
        "people say them. Conversational pace, no pause before the first word. Never add, drop, translate, summarise, answer or " +
        "comment on anything."
    private var speakInstructions = SPEAK_INSTRUCTIONS

    // capture
    private var captureThread: Thread? = null
    @Volatile private var capturing = false
    @Volatile private var recorder: AudioRecord? = null
    // playback
    private val queue = ConcurrentLinkedQueue<ByteArray>()
    private var playThread: Thread? = null
    @Volatile private var track: AudioTrack? = null
    @Volatile private var playedUntil = 0L        // when the sound handed to the track will have been heard (a clock)
    @Volatile private var currentResponse = ""
    @Volatile private var cancelledResponse = ""
    @Volatile private var responseOpen = false    // the model is still producing the response now playing
    // Speech given to the line, by job and then by the response that says it, checked against the transcript when
    // the response is done (what was spoken is logged as given, or as different); the speaker's last committed
    // utterance, one id per sentence, sent with the tool call it becomes.
    private val speechTexts = java.util.concurrent.ConcurrentHashMap<String, String>()
    private val expectedSpeech = java.util.concurrent.ConcurrentHashMap<String, String>()
    @Volatile private var speechCount = 0
    @Volatile private var lastCommittedItem = ""
    // A committed turn is routed only once the speaker has stayed quiet a moment longer (28 Nov 2026: a pause in
    // the middle of a sentence committed it in two pieces, and each piece became a turn of its own). Speech starting
    // again within the window holds the route; the next commit routes both pieces as one; a start that never commits
    // (noise) is routed after a longer wait, so nothing is lost.
    private const val COMMIT_SETTLE_MS = 250L   // the semantic turn detector already waits for the thought to end (29 Nov 2026)
    private const val COMMIT_SETTLE_HALF_MS = 1100L   // a piece that reads unfinished ("…aur", "…ko", two words) waits this long for the rest (30 Nov 2026)
    private const val COMMIT_SETTLE_MAX_MS = 4000L
    // A transcript ending on one of these is a sentence cut in the middle: the next piece belongs to it.
    private val CONNECTORS = setOf("aur", "ki", "ke", "ka", "ko", "se", "me", "mein", "par", "pe", "jo", "phir", "fir", "toh", "to", "ya",
        "mere", "meri", "mera", "uska", "uski", "usko", "isko", "iska", "iski", "wo", "woh", "ye", "yeh", "aaj", "kal", "parso", "then", "and",
        "or", "the", "for", "with", "at", "on", "in", "my", "our", "और", "की", "के", "का", "को", "से", "में", "पर", "जो", "फिर", "तो", "या",
        "मेरे", "मेरी", "मेरा", "उसका", "उसकी", "उसको", "इसको", "इसका", "इसकी", "वो", "ये", "आज", "कल", "परसों")

    /** Does the transcript so far read like a finished sentence? A full stop, or three or more words not ending on a connector. */
    private fun looksFinished(text: String): Boolean {
        val t = text.trim()
        if (t.isEmpty()) return true
        if (t.endsWith("।") || t.endsWith(".") || t.endsWith("?") || t.endsWith("!")) return true
        val words = t.split(Regex("\\s+"))
        if (words.size < 3) return SMALL_TALK.matches(t)
        val last = words.last().trim { !it.isLetter() }.lowercase()
        return last !in CONNECTORS
    }
    private val main = android.os.Handler(android.os.Looper.getMainLooper())
    // The transcript goes to the server itself the moment it is final (28 Nov 2026): no tool call asked of the model
    // to relay the words (about a second saved every turn, and no second turn out of a pause). Pieces of one
    // sentence committed across a pause are joined. A greeting or small talk is answered by the voice itself.
    @Volatile private var transcriptDirect = false
    private val pendingTranscript = StringBuilder()
    private val turnNow = Runnable { if (open && manualTurns) { if (transcriptDirect) flushTranscript() else routeTurn() } }
    private val SMALL_TALK = Regex(
        "^(?:(?:hi+|hii+|hello+|hey+|helo|namaste|namaskar|namastey|good (?:morning|afternoon|evening|night)|kaise ho|kaise hain|kaisa hai|" +
            "how are you|how r u|how do you do|what's up|thank you|thanks|thank u|shukriya|dhanyavad|dhanyawad|bye|ok bye|good ?bye|" +
            "नमस्ते|नमस्कार|हेलो|हैलो|हाय|हाइ|कैसे हो|कैसे हैं|शुक्रिया|धन्यवाद|बाय|थैंक यू|गुड मॉर्निंग|गुड नाइट)" +
            "[\\s,!.?।]*(?:sir|jarvis|ji|bhai|सर|जार्विस|जी)?[\\s,!.?।]*){1,3}$",
        RegexOption.IGNORE_CASE,
    )
    // the clock
    @Volatile private var startedAt = 0L
    @Volatile private var lastActivity = 0L
    @Volatile private var toolsPending = 0
    private var watchThread: Thread? = null
    private var heardText = ""

    private fun emit(event: String, data: JSONObject = JSONObject()) {
        val native = nativeHandler
        try { (native ?: listener)?.invoke(event, data) } catch (_: Throwable) {}
    }

    private fun send(obj: JSONObject): Boolean {
        val type = obj.optString("type")
        if (type != "input_audio_buffer.append") Log.d(TAG, "-> $type${if (responseOpen) " (response open)" else ""}")
        return try { ws?.send(obj.toString()) ?: false } catch (_: Throwable) { false }
    }

    /** What waits while the model is still producing a response: a second response asked for meanwhile is refused
     *  ("Conversation already has an active response"), so a line to say or a form's answer is held until the
     *  current response is done, then sent in order (28 Nov 2026). The server's own word settles the bookkeeping:
     *  a refused create goes back to the front of the line, a cancel that found nothing frees it, and a create the
     *  server never acknowledged is written off after a few seconds, so nothing waits for ever. */
    private val held = ConcurrentLinkedDeque<JSONObject>()
    @Volatile private var responseAcked = false     // the server said response.created for what is open now
    @Volatile private var lastCreate: JSONObject? = null
    @Volatile private var lastCreateAt = 0L

    private fun sendWhenFree(vararg objs: JSONObject) {
        if (responseOpen) {
            objs.forEach { held.addLast(it) }
            return
        }
        objs.forEach { sendNow(it) }
    }

    private fun sendNow(obj: JSONObject) {
        send(obj)
        if (obj.optString("type") == "response.create") {
            responseOpen = true  // taken until the server says done
            responseAcked = false
            lastCreate = obj
            lastCreateAt = SystemClock.elapsedRealtime()
        }
    }

    private fun flushHeld() {
        while (!responseOpen) {
            val next = held.pollFirst() ?: return
            sendNow(next)
        }
    }

    /** The server refused our create because one of its own was running: ours goes first once that one is done. */
    private fun retryLastCreate() {
        val again = lastCreate ?: return
        lastCreate = null
        held.addFirst(again)
        responseOpen = true
        responseAcked = true
    }

    private fun responseFinished() {
        responseOpen = false
        responseAcked = false
        lastCreate = null
        flushHeld()
    }

    // ---------------------------------------------------------------- the line
    /** Open the line. [config]: url, token, sessionJson (the session.update body as text), rate, bargeIn, bargeLevel,
     *  idleSeconds, maxSeconds, greeting. Returns false when it could not even start (no microphone permission…). */
    @Synchronized
    fun start(ctx: Context, config: JSONObject): Boolean {
        stop("restart", quiet = true)
        val app = ctx.applicationContext
        context = app
        val url = config.optString("url", "")
        val token = config.optString("token", "")
        val sessionJson = config.optString("sessionJson", "")
        if (url.isEmpty() || token.isEmpty() || sessionJson.isEmpty()) return false
        rate = config.optInt("rate", DEFAULT_RATE)
        bargeIn = config.optBoolean("bargeIn", true)
        bargeLevel = config.optInt("bargeLevel", 1200)
        idleMs = config.optLong("idleSeconds", 45) * 1000
        maxMs = config.optLong("maxSeconds", 14 * 60) * 1000
        greeting = config.optString("greeting", "")
        manualTurns = config.optBoolean("manualTurns", false)
        routeTool = config.optString("routeTool", "")
        transcriptDirect = config.optBoolean("transcriptDirect", false)
        speakInstructions = config.optString("speakInstructions", "").ifBlank { SPEAK_INSTRUCTIONS }
        pendingTranscript.setLength(0)
        routing = false
        val gen = ++generation
        // The microphone first (its real rate goes into the session), before anything is sent.
        val rec = openRecorder() ?: return false
        recorder = rec
        // One voice at a time: whatever the phone was saying stops, and "Hey JARVIS" steps aside while the line is open.
        try { TtsEngine.stop() } catch (_: Throwable) {}
        try { GrokVoice.stop() } catch (_: Throwable) {}
        WakeBus.paused = true
        startedAt = SystemClock.elapsedRealtime()
        lastActivity = startedAt
        toolsPending = 0
        heardText = ""
        cancelledResponse = ""
        currentResponse = ""
        responseOpen = false
        responseAcked = false
        lastCreate = null
        held.clear()
        queue.clear()
        speechTexts.clear()
        expectedSpeech.clear()
        lastCommittedItem = ""
        emit("state", JSONObject().put("state", "connecting"))
        val c = client ?: OkHttpClient.Builder().pingInterval(20, TimeUnit.SECONDS).connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.SECONDS).build().also { client = it }
        val session = try { JSONObject(sessionJson) } catch (_: Throwable) { return false }
        val request = Request.Builder().url(url).addHeader("Authorization", "Bearer $token").build()
        ws = c.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (gen != generation) return
                open = true
                Log.i(TAG, "line open")
                // The session: JARVIS's persona, the facts, the form. The microphone's real rate goes in (the server
                // reads whatever the phone can record).
                try {
                    val audio = session.optJSONObject("audio")
                    val input = audio?.optJSONObject("input")
                    input?.optJSONObject("format")?.put("rate", inRate)
                } catch (_: Throwable) {}
                webSocket.send(JSONObject().put("type", "session.update").put("session", session).toString())
                startPlayback(gen)
                startCapture(app, gen)
                startWatch(gen)
                emit("state", JSONObject().put("state", "open"))
                if (greeting.isNotBlank()) say(greeting)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (gen != generation) return
                try { handle(JSONObject(text)) } catch (e: Throwable) { Log.w(TAG, "bad message: ${e.message}") }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (gen != generation) return
                Log.w(TAG, "line failed: ${t.message}")
                emit("error", JSONObject().put("message", t.message ?: "connection failed").put("http", response?.code ?: 0))
                stop("failed")
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (gen != generation) return
                Log.i(TAG, "line closed: $code $reason")
                stop("closed")
            }
        })
        return true
    }

    @Synchronized
    fun stop(reason: String = "app", quiet: Boolean = false) {
        val wasOpen = open || ws != null
        if (wasOpen) Log.i(TAG, "line stop: $reason")
        generation++
        open = false
        capturing = false
        main.removeCallbacks(turnNow)
        pendingTranscript.setLength(0)
        try { ws?.close(1000, reason) } catch (_: Throwable) {}
        ws = null
        queue.clear()
        stopTrack()
        val rec = recorder
        recorder = null
        if (rec != null && captureThread == null) {
            // Opened for a line that never got going: let the microphone go here (a running capture does it itself).
            try { rec.release() } catch (_: Throwable) {}
        }
        speaking = false
        WakeBus.paused = false
        captureThread = null
        playThread = null
        watchThread = null
        if (wasOpen && !quiet) {
            val seconds = ((SystemClock.elapsedRealtime() - startedAt) / 1000).toInt()
            emit("state", JSONObject().put("state", "closed").put("reason", reason).put("seconds", seconds))
        }
    }

    /** A response that says [text] and nothing else, out of band: the model is given only this text (no conversation,
     *  no tools), so it can neither answer the speaker itself nor add to the server's answer. The response carries
     *  the job's id, so the transcript of what was actually spoken is checked against the text when it is done. */
    private fun speechCreate(text: String): JSONObject {
        val job = "sp_${++speechCount}"
        speechTexts[job] = text
        val input = JSONArray().put(JSONObject().put("type", "message").put("role", "user")
            .put("content", JSONArray().put(JSONObject().put("type", "input_text").put("text", text))))
        val response = JSONObject().put("conversation", "none").put("output_modalities", JSONArray().put("audio"))
            .put("tool_choice", "none").put("input", input).put("instructions", speakInstructions)
            .put("metadata", JSONObject().put("speech_job", job))
        return JSONObject().put("type", "response.create").put("response", response)
    }

    /** The JARVIS server's answer to a form. With manual turns the call is closed in the conversation with a bare ok
     *  (nothing the model could read out later) and the server's "say" line is spoken out of band; otherwise the
     *  model reads the "say" line of the result back itself (or says what went wrong). */
    fun toolResult(callId: String, output: String) {
        toolsPending = maxOf(0, toolsPending - 1)
        lastActivity = SystemClock.elapsedRealtime()
        if (manualTurns) {
            val say = try { JSONObject(output).optString("say", "") } catch (_: Throwable) { "" }
            if (callId.isBlank()) {
                // The transcript went straight to the server: there is no function call to close, only the line to say.
                if (say.isNotBlank()) sendWhenFree(speechCreate(say))
                return
            }
            val closing = JSONObject().put("type", "conversation.item.create").put("item", JSONObject()
                .put("type", "function_call_output").put("call_id", callId).put("output", JSONObject().put("ok", true).toString()))
            if (say.isNotBlank()) sendWhenFree(closing, speechCreate(say)) else sendWhenFree(closing)
            return
        }
        val speak = JSONObject().put("type", "response.create")
        sendWhenFree(
            JSONObject().put("type", "conversation.item.create").put("item", JSONObject()
                .put("type", "function_call_output").put("call_id", callId).put("output", output)),
            speak,
        )
    }

    /** Make the line say [text] now, word for word (a greeting, a reminder that fired, a line the app built, the
     *  server's on-it line while it works). */
    fun say(text: String) {
        if (text.isBlank()) return
        lastActivity = SystemClock.elapsedRealtime()
        if (manualTurns) {
            sendWhenFree(speechCreate(text))
            return
        }
        val response = JSONObject()
            .put("instructions", "Say this to the user now, exactly as written and nothing else, in the script it is written in: $text")
        sendWhenFree(JSONObject().put("type", "response.create").put("response", response))
    }

    /** The cancel for what is being said now: by the response's id, so a line spoken out of band is the one cut. */
    private fun cancelCreate(): JSONObject {
        val cancel = JSONObject().put("type", "response.cancel")
        if (currentResponse.isNotEmpty()) cancel.put("response_id", currentResponse)
        return cancel
    }

    /** While the server works on something slow: one short, natural line in the speaker's language that JARVIS is on
     *  it (the model words it afresh each time, so it never sounds like a recording); nothing about the answer. */
    fun ack(language: String) {
        lastActivity = SystemClock.elapsedRealtime()
        val lang = if (language == "hi") "Hindi (Devanagari words), or Hinglish if the speaker spoke Hinglish" else "the language the speaker used last"
        val response = JSONObject()
            .put("instructions", "The speaker has asked for something and the answer is being worked out; it may take a few seconds. " +
                "Say ONE short natural sentence, as a calm personal assistant would, in $lang, that you are on it and it may take a " +
                "moment. Vary the wording from any earlier such line in this conversation. Never answer the question itself, never " +
                "guess at it, never say you cannot do it or have no access: the answer is on its way. Say nothing about what it might " +
                "be, ask nothing, add nothing else.")
        if (manualTurns) response.put("tool_choice", "none").put("output_modalities", JSONArray().put("audio"))
        sendWhenFree(JSONObject().put("type", "response.create").put("response", response))
    }

    /** The transcript of what the speaker just said, joined from its pieces, goes to the app as the turn (28 Nov
     *  2026): a greeting or small talk is answered by the voice itself in one warm line; everything else is the
     *  server's. Nothing is asked of the model to carry the words. */
    private fun flushTranscript() {
        val text = pendingTranscript.toString().replace(Regex("\\s+"), " ").trim()
        pendingTranscript.setLength(0)
        if (text.isEmpty()) return
        heardText = ""
        emit("heard", JSONObject().put("text", text).put("final", true))
        if (text.split(' ').size <= 6 && SMALL_TALK.matches(text)) {
            respondSmallTalk(text)
            return
        }
        toolsPending++
        lastActivity = SystemClock.elapsedRealtime()
        emit("tool", JSONObject().put("callId", "").put("name", "talk")
            .put("arguments", JSONObject().put("said", text).toString()).put("utterance", lastCommittedItem))
    }

    /** "Hello", "kaise ho", "thank you": the voice answers by itself, warmly, in one line, in the speaker's language;
     *  nothing reaches the server, so there is nothing to wait for. */
    private fun respondSmallTalk(text: String) {
        val response = JSONObject().put("tool_choice", "none").put("output_modalities", JSONArray().put("audio"))
            .put("instructions", "The speaker just greeted you or made small talk (\"$text\"). Reply with ONE short, warm line as " +
                "his personal assistant, in the same language and script he used (Devanagari for Hindi, Roman Hinglish for " +
                "Hinglish, English only for English), at most eight words, at most one \"Sir\"; no question except an inviting " +
                "\"boliye\" when it fits; nothing about tasks or lists; nothing else.")
        sendWhenFree(JSONObject().put("type", "response.create").put("response", response))
    }

    /** The speaker's turn is committed: ask for the tool call that carries it (and nothing spoken), the one way a
     *  turn reaches the server when the session does not answer by itself. */
    private fun routeTurn() {
        lastActivity = SystemClock.elapsedRealtime()
        val response = JSONObject().put("instructions", ROUTE_INSTRUCTIONS).put("output_modalities", JSONArray().put("text"))
        if (routeTool.isNotBlank()) response.put("tool_choice", JSONObject().put("type", "function").put("name", routeTool))
        else response.put("tool_choice", "required")
        routing = true
        sendWhenFree(JSONObject().put("type", "response.create").put("response", response))
    }

    /** Stop the voice mid-sentence (the person tapped): the model drops the rest of that reply. */
    fun interrupt() {
        if (!speaking) return
        val stillProducing = responseOpen && responseAcked
        val cancel = cancelCreate()
        cutPlayback()
        if (stillProducing) send(cancel)
    }

    fun status(): JSONObject = JSONObject().put("open", open).put("speaking", speaking)
        .put("seconds", if (startedAt > 0) (SystemClock.elapsedRealtime() - startedAt) / 1000 else 0)

    // ---------------------------------------------------------------- what the server says
    private fun handle(msg: JSONObject) {
        val t0 = msg.optString("type")
        if (!t0.endsWith(".delta") && t0 != "rate_limits.updated") Log.d(TAG, "<- $t0")  // the event trace (audio and text deltas left out)
        when (val t = msg.optString("type")) {
            "error" -> {
                val err = msg.optJSONObject("error")
                val text = err?.optString("message")?.takeIf { it.isNotBlank() } ?: msg.toString().take(300)
                Log.w(TAG, "server error: $text")
                when {
                    text.contains("active response", ignoreCase = true) -> retryLastCreate()   // ours waits for theirs
                    text.contains("Cancellation failed", ignoreCase = true) -> responseFinished()  // nothing was running
                }
                emit("error", JSONObject().put("message", text))
            }
            "input_audio_buffer.speech_started" -> {
                lastActivity = SystemClock.elapsedRealtime()
                if (manualTurns && main.hasCallbacks(turnNow)) {
                    // He went on talking after a commit: the turn waits for the next piece (or a long quiet).
                    main.removeCallbacks(turnNow)
                    main.postDelayed(turnNow, COMMIT_SETTLE_MAX_MS)
                }
                if (speaking && bargeIn) {
                    // He talked over JARVIS: the voice stops at once and the model drops the rest of that reply
                    // (asked only while the model is still producing it; sound already here is simply dropped).
                    val stillProducing = responseOpen && responseAcked
                    val cancel = cancelCreate()
                    cutPlayback()
                    if (stillProducing) send(cancel)
                    emit("barge", JSONObject())
                }
                emit("listening", JSONObject().put("on", true))
            }
            "input_audio_buffer.speech_stopped" -> {
                lastActivity = SystemClock.elapsedRealtime()
                emit("listening", JSONObject().put("on", false))
            }
            "input_audio_buffer.committed" -> {
                lastCommittedItem = msg.optString("item_id", "")  // one id per sentence the speaker finished
                if (manualTurns && !transcriptDirect) {
                    main.removeCallbacks(turnNow)
                    main.postDelayed(turnNow, COMMIT_SETTLE_MS)
                }
            }
            "conversation.item.input_audio_transcription.completed" -> {
                val text = msg.optString("transcript", "").trim()
                if (manualTurns && transcriptDirect) {
                    // The words are final: they go to the server after a short quiet (a pause in the middle of a
                    // sentence joins the next piece to this one), without asking the model for anything.
                    if (text.isNotEmpty()) {
                        if (pendingTranscript.isNotEmpty()) pendingTranscript.append(' ')
                        pendingTranscript.append(text)
                        heardText = pendingTranscript.toString()
                        emit("heard", JSONObject().put("text", heardText).put("final", false))
                    }
                    main.removeCallbacks(turnNow)
                    // A finished sentence goes at once; a piece cut in the middle waits for the rest a while longer.
                    main.postDelayed(turnNow, if (looksFinished(pendingTranscript.toString())) COMMIT_SETTLE_MS else COMMIT_SETTLE_HALF_MS)
                } else if (text.isNotBlank()) {
                    heardText = text
                    emit("heard", JSONObject().put("text", text).put("final", false))
                }
            }
            "conversation.item.input_audio_transcription.updated" -> {
                val text = msg.optString("transcript", "")
                if (text.isNotBlank() && !(manualTurns && transcriptDirect)) {
                    heardText = text
                    emit("heard", JSONObject().put("text", text).put("final", false))
                }
            }
            "response.created" -> {
                lastActivity = SystemClock.elapsedRealtime()
                responseOpen = true
                responseAcked = true
                lastCreate = null
                val response = msg.optJSONObject("response")
                val rid = response?.optString("id", "") ?: ""
                if (rid.isNotEmpty()) {
                    currentResponse = rid  // the one a cancel names, from the first moment
                    val job = response?.optJSONObject("metadata")?.optString("speech_job", "") ?: ""
                    val text = if (job.isNotEmpty()) speechTexts.remove(job) else null
                    if (text != null) expectedSpeech[rid] = text
                }
                if (heardText.isNotBlank()) {
                    emit("heard", JSONObject().put("text", heardText).put("final", true))
                    heardText = ""
                }
            }
            "response.output_audio.delta" -> {
                val rid = msg.optString("response_id", "")
                if (rid.isNotEmpty() && rid == cancelledResponse) return
                if (rid != currentResponse) currentResponse = rid
                val delta = msg.optString("delta", "")
                if (delta.isEmpty()) return
                val bytes = try { Base64.decode(delta, Base64.DEFAULT) } catch (_: Throwable) { return }
                if (bytes.isNotEmpty()) queue.add(bytes)
            }
            "response.output_audio_transcript.done", "response.audio_transcript.done" -> {
                val rid = msg.optString("response_id", "")
                val text = msg.optString("transcript", "")
                val expected = if (rid.isNotEmpty()) expectedSpeech.remove(rid) else null
                if (expected != null && rid != cancelledResponse) checkSpoken(expected, text)
                if (rid.isNotEmpty() && rid == cancelledResponse) return
                if (text.isNotBlank()) emit("said", JSONObject().put("text", text))
            }
            "response.function_call_arguments.done" -> {
                toolsPending++
                routing = false
                lastActivity = SystemClock.elapsedRealtime()
                if (heardText.isNotBlank()) {
                    // The sentence is final once the model acts on it (JARVIS's relay hands it over this way, 30 Nov 2026).
                    emit("heard", JSONObject().put("text", heardText).put("final", true))
                    heardText = ""
                }
                emit("tool", JSONObject().put("callId", msg.optString("call_id", "")).put("name", msg.optString("name", ""))
                    .put("arguments", msg.optString("arguments", "{}")).put("utterance", lastCommittedItem))
            }
            "jarvis.card", "jarvis.note" -> {
                // JARVIS's own relay (GPT-Live, 30 Nov 2026) passes a card or a note for the app straight through.
                lastActivity = SystemClock.elapsedRealtime()
                emit(if (t == "jarvis.card") "card" else "note", msg)
            }
            "response.done" -> {
                lastActivity = SystemClock.elapsedRealtime()
                if (routing) {
                    // The tool-only response ended without its tool call (the model answered instead): nothing was
                    // spoken (text only) and nothing reaches the server; said here so it shows in the log.
                    routing = false
                    Log.w(TAG, "a routed turn gave no tool call: ${msg.optJSONObject("response")?.optString("status")}")
                }
                val usage = msg.optJSONObject("response")?.optJSONObject("usage") ?: msg.optJSONObject("usage")
                val billed = usage?.optDouble("billable_audio_seconds", 0.0) ?: 0.0
                if (billed > 0) emit("usage", JSONObject().put("seconds", billed))
                responseFinished()  // a line or a form's answer that waited for this response goes now
            }
            else -> if (t.isEmpty()) Log.d(TAG, "message without a type")
        }
    }

    // ---------------------------------------------------------------- the microphone
    private fun startCapture(ctx: Context, gen: Int) {
        capturing = true
        val rec0 = recorder ?: openRecorder()
        if (rec0 == null) {
            emit("error", JSONObject().put("message", "The microphone could not be opened."))
            stop("mic")
            return
        }
        recorder = rec0
        captureThread = Thread({
            val rec: AudioRecord = rec0
            val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
            try {
                am.requestAudioFocus(null, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                try { AutomaticGainControl.create(rec.audioSessionId)?.enabled = false } catch (_: Throwable) {}
                try { NoiseSuppressor.create(rec.audioSessionId)?.enabled = true } catch (_: Throwable) {}
                try { AcousticEchoCanceler.create(rec.audioSessionId)?.enabled = true } catch (_: Throwable) {}
                rec.startRecording()
                val frameBytes = inRate * 2 * FRAME_MS / 1000
                val pcm = ByteArray(frameBytes)
                val silence = ByteArray(frameBytes)
                var lastLevelAt = 0L
                while (capturing && gen == generation) {
                    var got = 0
                    while (got < frameBytes && capturing && gen == generation) {
                        val n = rec.read(pcm, got, frameBytes - got)
                        if (n <= 0) break
                        got += n
                    }
                    if (got < frameBytes) continue
                    val level = rms(pcm)
                    RoomSense.feed(level.toDouble(), speaking, "live")  // the room's sound, for the check before speaking
                    val now = SystemClock.elapsedRealtime()
                    if (now - lastLevelAt > 150) {
                        lastLevelAt = now
                        emit("level", JSONObject().put("level", level))
                    }
                    // While JARVIS speaks, only a voice clearly above the echo goes up (and only when barge-in is on);
                    // otherwise the server hears silence and never answers the phone's own voice.
                    val bytes = if (speaking && (!bargeIn || level < bargeLevel)) silence else pcm
                    val b64 = Base64.encodeToString(bytes, Base64.NO_WRAP)
                    send(JSONObject().put("type", "input_audio_buffer.append").put("audio", b64))
                }
            } catch (e: Throwable) {
                Log.w(TAG, "capture failed: ${e.message}")
                emit("error", JSONObject().put("message", "Microphone: ${e.message ?: "failed"}"))
            } finally {
                try { rec.stop() } catch (_: Throwable) {}
                try { rec.release() } catch (_: Throwable) {}
                if (recorder === rec) recorder = null
                try { am.abandonAudioFocus(null) } catch (_: Throwable) {}
            }
        }, "jarvis-live-mic").also { it.start() }
    }

    /** The microphone at the line's rate, or at 16 kHz when the phone cannot record at 24 kHz (the session is told). */
    private fun openRecorder(): AudioRecord? {
        for (candidate in intArrayOf(rate, 16000)) {
            val minBuf = AudioRecord.getMinBufferSize(candidate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            if (minBuf <= 0) continue
            try {
                val rec = AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION, candidate, AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT, maxOf(minBuf, candidate * 2))  // a second of room
                if (rec.state == AudioRecord.STATE_INITIALIZED) {
                    inRate = candidate
                    return rec
                }
                rec.release()
            } catch (_: Throwable) {
            }
        }
        return null
    }

    private fun rms(pcm: ByteArray): Int {
        var sum = 0.0
        var n = 0
        var i = 0
        while (i + 1 < pcm.size) {
            val s = ((pcm[i + 1].toInt() shl 8) or (pcm[i].toInt() and 0xFF)).toShort().toInt()
            sum += (s * s).toDouble()
            n++
            i += 2
        }
        return if (n == 0) 0 else sqrt(sum / n).toInt()
    }

    // ---------------------------------------------------------------- the voice
    // The first sound of a line waits until PREBUFFER_MS of it are in hand (or PREBUFFER_MAX_MS have passed), and a line
    // that ran dry mid-way resumes with RESUME_MS in hand (3 Dec 2026): the sound travels OpenAI -> the relay -> the phone,
    // and any hiccup longer than what the track held was a hole in the middle of a Hindi word. The first word comes
    // 0.4 s later; the words after it never break.
    private const val PREBUFFER_MS = 400L
    private const val PREBUFFER_MAX_MS = 700L
    private const val RESUME_MS = 200L

    private fun startPlayback(gen: Int) {
        playThread = Thread({
            var player: AudioTrack? = null
            try {
                val minBuf = AudioTrack.getMinBufferSize(rate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)
                val out: AudioTrack = AudioTrack.Builder()
                    .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ASSISTANT)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                    .setAudioFormat(AudioFormat.Builder().setEncoding(AudioFormat.ENCODING_PCM_16BIT).setSampleRate(rate)
                        .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
                    .setBufferSizeInBytes(maxOf(minBuf, rate * 2))  // a second of room in the track itself
                    .setTransferMode(AudioTrack.MODE_STREAM)
                    .apply { if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY) }
                    .build()
                player = out
                track = out
                var started = false
                val waiting = ArrayList<ByteArray>()   // the first chunks of a line (or of a resume), held until enough are in hand
                var waitingBytes = 0
                var waitingSince = 0L
                var waitingFor = PREBUFFER_MS
                val bytesPerMs = rate * 2 / 1000
                fun write(chunk: ByteArray) {
                    val even = chunk.size - (chunk.size % 2)
                    if (even <= 0) return
                    out.write(chunk, 0, even)
                    // The sound just handed over plays after whatever is still in the track: a clock of when it
                    // will have been heard (the head position is unreliable across a flush).
                    val ms = even * 1000L / (rate * 2)
                    playedUntil = maxOf(playedUntil, SystemClock.elapsedRealtime()) + ms
                }
                fun release() {
                    for (c in waiting) write(c)
                    waiting.clear()
                    waitingBytes = 0
                    waitingSince = 0L
                }
                while (gen == generation) {
                    val chunk = queue.poll()
                    if (chunk != null) {
                        val now = SystemClock.elapsedRealtime()
                        if (!speaking) {
                            speaking = true
                            emit("speaking", JSONObject().put("on", true))
                        }
                        if (!started) {
                            out.play()
                            started = true
                        }
                        if (waitingSince == 0L && now >= playedUntil && waiting.isEmpty()) {
                            // The track is idle: a line is starting (or resuming after a dry spell). Hold its first
                            // chunks a moment so a late one never leaves a hole.
                            waitingSince = now
                            waitingFor = if (now >= playedUntil + 300) PREBUFFER_MS else RESUME_MS
                        }
                        if (waitingSince != 0L) {
                            waiting.add(chunk)
                            waitingBytes += chunk.size
                            if (waitingBytes >= waitingFor * bytesPerMs || now - waitingSince >= PREBUFFER_MAX_MS) release()
                            continue
                        }
                        write(chunk)
                        continue
                    }
                    val now = SystemClock.elapsedRealtime()
                    if (waitingSince != 0L && (now - waitingSince >= PREBUFFER_MAX_MS || !responseOpen)) {
                        release()  // a short line ("Ji."), or the line is over: what is in hand plays now
                    }
                    if (speaking && !responseOpen && waiting.isEmpty() && now >= playedUntil + 120) {
                        speaking = false
                        emit("speaking", JSONObject().put("on", false))
                    }
                    Thread.sleep(15)
                }
            } catch (e: Throwable) {
                Log.w(TAG, "playback failed: ${e.message}")
            } finally {
                track = null
                try { player?.pause(); player?.flush() } catch (_: Throwable) {}
                try { player?.release() } catch (_: Throwable) {}
            }
        }, "jarvis-live-voice").also { it.start() }
    }

    /** The rest of what JARVIS was saying is dropped (he talked over it, or tapped). */
    private fun cutPlayback() {
        cancelledResponse = currentResponse
        queue.clear()
        try {
            track?.pause()
            track?.flush()
            track?.play()
        } catch (_: Throwable) {}
        playedUntil = 0
        responseOpen = false
        if (speaking) {
            speaking = false
            emit("speaking", JSONObject().put("on", false))
        }
    }

    private fun stopTrack() {
        try { track?.pause(); track?.flush() } catch (_: Throwable) {}
    }

    // ---------------------------------------------------------------- what was actually spoken
    /** The transcript of a line spoken out of band against the text it was given: the same words (punctuation and
     *  case aside, a few characters of difference allowed) are logged as spoken as given; anything else as spoken
     *  differently, with both texts, so a voice that strays is seen and counted. */
    private fun checkSpoken(expected: String, spoken: String) {
        val a = plain(expected)
        val b = plain(spoken)
        val distance = editDistance(a, b)
        val allowed = maxOf(3, a.length / 10)
        val match = distance <= allowed || (b.isNotEmpty() && (a.contains(b) || b.contains(a)))
        if (match) Log.i(TAG, "spoke as given (${a.length} chars, distance $distance)")
        else Log.w(TAG, "spoke differently (distance $distance): given=\"$expected\" spoken=\"$spoken\"")
        emit("spoken", JSONObject().put("match", match).put("distance", distance).put("given", expected).put("spoken", spoken))
    }

    private fun plain(text: String): String =
        text.lowercase().replace(Regex("[\\p{Punct}\\u0964\\u0965\\s]+"), "")

    private fun editDistance(a: String, b: String): Int {
        if (a == b) return 0
        if (a.isEmpty()) return b.length
        if (b.isEmpty()) return a.length
        var prev = IntArray(b.length + 1) { it }
        var cur = IntArray(b.length + 1)
        for (i in 1..a.length) {
            cur[0] = i
            for (j in 1..b.length) {
                val cost = if (a[i - 1] == b[j - 1]) 0 else 1
                cur[j] = minOf(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            }
            val t = prev; prev = cur; cur = t
        }
        return prev[b.length]
    }

    // ---------------------------------------------------------------- the clock
    private fun startWatch(gen: Int) {
        watchThread = Thread({
            var lastPause = 0L
            while (gen == generation) {
                val now = SystemClock.elapsedRealtime()
                if (now - lastPause > 20_000) {
                    WakeBus.paused = true  // the pause expires by itself after a minute: keep it while the line is open
                    lastPause = now
                }
                if (now - startedAt > maxMs) {
                    stop("expired")
                    break
                }
                if (!speaking && toolsPending == 0 && now - lastActivity > idleMs) {
                    stop("idle")
                    break
                }
                // A create the server never acknowledged (lost, or refused in a way it did not say): written off, so
                // whatever waits behind it is not held for ever.
                if (responseOpen && !responseAcked && lastCreate != null && now - lastCreateAt > 3000) {
                    Log.w(TAG, "a response was never created: moving on")
                    responseFinished()
                }
                Thread.sleep(500)
            }
        }, "jarvis-live-watch").also { it.start() }
    }
}
