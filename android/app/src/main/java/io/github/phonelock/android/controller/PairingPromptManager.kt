package io.github.phonelock.android.controller

import io.github.phonelock.android.core.PairDirection
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.util.UUID

/**
 * Bridges the blocking pairing session and the UI. Only one prompt can exist at a time;
 * the session waits on [Pending.decision] while the dialog calls [resolve].
 */
class PairingPromptManager {
    data class Prompt(
        val id: String,
        val peerId: String,
        val peerName: String,
        val sas: String,
        val direction: PairDirection,
    )

    class Pending internal constructor(
        val prompt: Prompt,
        internal val decision: CompletableDeferred<Boolean>,
    )

    private val lock = Any()
    private var pending: Pending? = null
    private val _prompt = MutableStateFlow<Prompt?>(null)
    val prompt: StateFlow<Prompt?> = _prompt.asStateFlow()

    fun open(peerId: String, peerName: String, sas: String, direction: PairDirection): Pending {
        synchronized(lock) {
            check(pending == null) { "a pairing prompt is already pending" }
            val prompt = Prompt(UUID.randomUUID().toString(), peerId, peerName, sas, direction)
            val created = Pending(prompt, CompletableDeferred())
            pending = created
            _prompt.value = prompt
            return created
        }
    }

    /** A user's explicit confirm/decline. Returns false when the id is stale. */
    fun resolve(id: String, accept: Boolean): Boolean {
        synchronized(lock) {
            val current = pending ?: return false
            if (current.prompt.id != id) return false
            pending = null
            _prompt.value = null
            current.decision.complete(accept)
            return true
        }
    }

    /** Session-side cleanup after the peer rejected, the dialog timed out, or we failed. */
    fun clear(id: String) {
        synchronized(lock) {
            val current = pending ?: return
            if (current.prompt.id != id) return
            pending = null
            _prompt.value = null
            current.decision.cancel()
        }
    }

    /**
     * Activity became invisible (or the service is stopping): treat any outstanding prompt
     * as declined. The session sends pair_reject and never saves a key.
     */
    fun cancelPending(): Boolean {
        synchronized(lock) {
            val current = pending ?: return false
            pending = null
            _prompt.value = null
            current.decision.complete(false)
            return true
        }
    }
}
