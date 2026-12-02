package persona.spacepro.ui

import androidx.annotation.StringRes
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.stringResource
import com.pico.spatial.ui.design.PicoTheme
import persona.core.contracts.AgentState
import persona.spacepro.R

/**
 * Semantic accent tokens layered cleanly onto PICO OS 6 Cloud Crystal (`PicoTheme`).
 * Approvals and Needs You use calm amber attention accents rather than error red (CE-005 / Persona color hierarchy).
 */
object SpatialAccents {
    val AttentionAmber = Color(0xFFF59E0B)
    val AttentionAmberContainer = Color(0x33F59E0B)
    val WorkingGreen = Color(0xFF34D399)
    val WorkingGreenContainer = Color(0x2E34D399)
    val UnreadBlue = Color(0xFF60A5FA)
    val UnreadBlueContainer = Color(0x2E60A5FA)
    val NeutralSurface = Color(0x1EFFFFFF)
    val UserBubbleSurface = Color(0x383B82F6)
    val TerminalSurface = Color(0xD9090D16)
    val TerminalText = Color(0xFFE2E8F0)
    val TerminalPrompt = Color(0xFF38BDF8)
    val DangerRed = Color(0xFFEF4444)
    val DangerContainer = Color(0x33EF4444)
}

@Composable
fun agentStateColor(state: AgentState): Color = when (state) {
    AgentState.NeedsYou -> SpatialAccents.AttentionAmber
    AgentState.Working -> SpatialAccents.WorkingGreen
    AgentState.Unread -> SpatialAccents.UnreadBlue
    AgentState.Idle -> PicoTheme.colorScheme.labelTertiary
    AgentState.Offline -> PicoTheme.colorScheme.labelQuaternary
    AgentState.Unknown -> PicoTheme.colorScheme.labelQuaternary
}

@StringRes
fun agentStateLabelRes(state: AgentState): Int = when (state) {
    AgentState.NeedsYou -> R.string.spacepro_state_needs_you
    AgentState.Working -> R.string.spacepro_state_working
    AgentState.Unread -> R.string.spacepro_state_unread
    AgentState.Idle -> R.string.spacepro_state_seen
    AgentState.Offline -> R.string.spacepro_state_offline
    AgentState.Unknown -> R.string.spacepro_state_unknown
}

@Composable
fun interactionKindLabel(kind: String): String = stringResource(
    when (kind) {
        "permission" -> R.string.spacepro_request_kind_permission
        "plan" -> R.string.spacepro_request_kind_plan
        "question" -> R.string.spacepro_request_kind_question
        "screen" -> R.string.spacepro_request_kind_screen
        else -> R.string.spacepro_request_kind_other
    },
)
