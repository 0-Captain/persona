package persona.spacepro.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.ButtonDefaults
import com.pico.spatial.ui.design.Icon
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text
import persona.spacepro.R
import persona.spacepro.state.SpatialAppController

/**
 * Volumetric Spatial Voice Orb container (`Form.Volumetric`, `persona_voice_orb_window`).
 * Provides a compact floating voice-command orb and quick hands-free prompts linked to Persona Assistant.
 */
@Composable
fun VoiceOrbVolumeWindow(
    controller: SpatialAppController,
    modifier: Modifier = Modifier,
) {
    val state by controller.state.collectAsState()
    val statusPrompt = stringResource(R.string.spacepro_voice_prompt_status)
    val summaryPrompt = stringResource(R.string.spacepro_voice_prompt_summary)

    Box(
        modifier = modifier
            .fillMaxSize()
            .padding(24.dp),
        contentAlignment = Alignment.Center,
    ) {
        Column(
            modifier = Modifier
                .clip(RoundedCornerShape(28.dp))
                .background(SpatialAccents.NeutralSurface)
                .padding(24.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(72.dp)
                    .clip(CircleShape)
                    .background(
                        if (state.voiceListening) SpatialAccents.AttentionAmberContainer
                        else SpatialAccents.UserBubbleSurface,
                    ),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    painter = painterResource(R.drawable.ic_spacepro_voice),
                    contentDescription = stringResource(R.string.spacepro_voice_orb_title),
                    modifier = Modifier.size(32.dp),
                    tint = if (state.voiceListening) SpatialAccents.AttentionAmber else PicoTheme.colorScheme.labelPrimary,
                )
            }

            Text(
                text = stringResource(R.string.spacepro_voice_orb_title),
                style = PicoTheme.typography.titleLarge,
                color = PicoTheme.colorScheme.labelPrimary,
            )
            Text(
                text = stringResource(R.string.spacepro_voice_orb_subtitle),
                style = PicoTheme.typography.bodySmall,
                color = PicoTheme.colorScheme.labelSecondary,
            )

            Button(
                onClick = controller::toggleVoiceListening,
                size = ButtonDefaults.Regular,
                colors = ButtonDefaults.buttonColors(
                    containerColor = if (state.voiceListening) SpatialAccents.AttentionAmber else PicoTheme.colorScheme.fillPrimary,
                    contentColor = PicoTheme.colorScheme.labelPrimaryLight,
                ),
            ) {
                Text(
                    text = stringResource(
                        if (state.voiceListening) R.string.spacepro_voice_orb_stop
                        else R.string.spacepro_voice_orb_listen,
                    ),
                    maxLines = 1,
                )
            }

            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = { controller.dispatchVoicePrompt(statusPrompt) },
                    size = ButtonDefaults.Small,
                ) {
                    Text(text = stringResource(R.string.spacepro_state_needs_you), maxLines = 1)
                }
                Button(
                    onClick = { controller.dispatchVoicePrompt(summaryPrompt) },
                    size = ButtonDefaults.Small,
                ) {
                    Text(text = stringResource(R.string.spacepro_nav_agents), maxLines = 1)
                }
            }
        }
    }
}
