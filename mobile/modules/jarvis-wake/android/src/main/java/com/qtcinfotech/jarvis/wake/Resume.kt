package com.qtcinfotech.jarvis.wake

/**
 * Pause and carry on, for the voice-only conversations with the app closed (LiveLoop, ConversationLoop; his ask,
 * 11 Dec 2026), the same rules as the app's own (src/lib/conversation.tsx pauseTalk / resumeTalk): JARVIS
 * mid-sentence says the rest; a question it was waiting on is asked again; after more than ten minutes it asks
 * "Hum X ki baat kar rahe the, wahin se chalein?".
 */
internal object Resume {
    /** Paused longer than this: carrying on first asks whether to go back to what they were talking about. */
    const val RECAP_AFTER_MS = 10 * 60_000L
    /** A pause nobody comes back to ends the conversation, so "Hey JARVIS" is never left off for good. */
    const val PAUSE_MAX_MS = 30 * 60_000L

    private val SENTENCE = Regex("[^।.!?]+[।.!?]*\\s*")
    private val DEVANAGARI = Regex("[\\u0900-\\u097F]")

    /** A line this short is said again whole: a part of it from the middle sounded like reading from nowhere (12 Dec 2026). */
    const val SHORT_LINE_CHARS = 160

    /** What is left of a line that had been playing for playedMs, from the start of the sentence it was in (at least
     *  its last sentence), backed off a second and a half for the voice running behind the estimate. About 13 letters
     *  a second, after the half second the voice takes to start. A short line comes back whole. */
    fun restAfter(text: String, playedMs: Long): String {
        if (text.trim().length <= SHORT_LINE_CHARS) return text.trim()
        val spoken = maxOf(0.0, (playedMs - 600 - 1500) / 1000.0 * 13)
        val parts = SENTENCE.findAll(text).map { it.value }.toList().ifEmpty { listOf(text) }
        var upTo = 0
        var from = 0
        for ((i, part) in parts.withIndex()) {
            upTo += part.length
            if (upTo <= spoken) from = i + 1
        }
        return parts.drop(minOf(from, parts.size - 1)).joinToString("").trim()
    }

    /** The first few words of what they were talking about. */
    fun topicOf(text: String): String {
        val words = text.trim().trimEnd('?', '!', '.', '।').split(Regex("\\s+")).filter { it.isNotEmpty() }
        return if (words.size > 8) words.take(8).joinToString(" ") + "…" else words.joinToString(" ")
    }

    fun isHindi(text: String): Boolean = DEVANAGARI.containsMatchIn(text)

    /** "Hum X ki baat kar rahe the, wahin se chalein?" in the language he is being spoken to in. */
    fun recap(topic: String, hindi: Boolean): String =
        if (hindi) "हम “${topicOf(topic)}” की बात कर रहे थे, वहीं से चलें?"
        else "We were talking about “${topicOf(topic)}”. Shall we carry on from there?"
}
