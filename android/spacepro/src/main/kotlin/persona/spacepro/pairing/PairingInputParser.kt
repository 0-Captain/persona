package persona.spacepro.pairing

import persona.core.domain.Pairing
import java.net.URI

/** Parsed pairing input accepted from headset QR scanning, deep links, or manual entry. */
data class ParsedPairingInput(
    val url: String,
    val token: String,
    val hubId: String? = null,
    val fingerprint: String? = null,
    val alternates: List<String> = emptyList(),
)

object PairingInputParser {
    fun parse(rawInput: String, manualToken: String = ""): ParsedPairingInput? {
        val trimmed = rawInput.trim()
        if (trimmed.isEmpty()) return null

        Pairing.parse(trimmed)?.let { parsed ->
            val candidates = (listOf(parsed.url) + parsed.alt)
                .mapNotNull(::normalizeUrl)
                .distinct()
            val primary = candidates.firstOrNull() ?: return null
            return ParsedPairingInput(
                url = primary,
                token = parsed.token,
                hubId = parsed.hub?.takeIf(String::isNotBlank),
                fingerprint = parsed.fp?.takeIf(String::isNotBlank),
                alternates = candidates.drop(1),
            )
        }

        val normalizedUrl = normalizeUrl(trimmed) ?: return null
        val token = manualToken.trim()
        if (token.isEmpty()) return null
        return ParsedPairingInput(
            url = normalizedUrl,
            token = token,
        )
    }

    fun normalizeUrl(raw: String): String? {
        val candidate = raw.trim().trimEnd('/')
        if (candidate.isEmpty() || candidate.any(Char::isWhitespace)) return null
        val withScheme = when {
            candidate.startsWith("https://", ignoreCase = true) -> candidate
            candidate.startsWith("http://", ignoreCase = true) -> candidate
            else -> "https://$candidate"
        }
        val uri = runCatching { URI(withScheme) }.getOrNull() ?: return null
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "https" && scheme != "http") return null
        val host = uri.host?.takeIf(String::isNotBlank) ?: return null
        if (scheme == "http" && !isPrivateOrLoopbackHost(host)) return null
        return withScheme
    }

    internal fun isPrivateOrLoopbackHost(host: String): Boolean {
        val lower = host.lowercase().trim('[', ']')
        if (lower == "localhost" || lower == "::1" || lower.endsWith(".local")) return true
        val parts = lower.split('.').mapNotNull { it.toIntOrNull() }
        if (parts.size != 4 || parts.any { it !in 0..255 }) return false
        return parts[0] == 127 ||
            parts[0] == 10 ||
            (parts[0] == 172 && parts[1] in 16..31) ||
            (parts[0] == 192 && parts[1] == 168) ||
            (parts[0] == 100 && parts[1] in 64..127)
    }
}
