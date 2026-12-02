package persona.spacepro.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.ButtonDefaults
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.design.TextField
import persona.spacepro.BuildConfig
import persona.spacepro.R
import persona.spacepro.hooks.PicoOsHooks
import persona.spacepro.i18n.SpatialLocale
import persona.spacepro.state.PairingStatus
import persona.spacepro.state.SettingsSection
import persona.spacepro.state.SpatialUiState
import persona.spacepro.state.WorkspaceMode

@Composable
fun SettingsPane(
    state: SpatialUiState,
    onSelectSection: (SettingsSection) -> Unit,
    onUpdateLink: (String) -> Unit,
    onUpdateToken: (String) -> Unit,
    onConnectHub: () -> Unit,
    onDisconnectHub: () -> Unit,
    onScanQr: () -> Unit,
    onEnterDemo: () -> Unit,
    onExitDemo: () -> Unit,
    onSelectLanguage: (String) -> Unit,
    onLaunchSystemQr: () -> Unit,
    onOpenVoiceOrb: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(start = 28.dp, end = 28.dp, bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            SettingsTabButton(
                label = stringResource(R.string.spacepro_settings_connection),
                selected = state.settingsSection == SettingsSection.Connection,
                onClick = { onSelectSection(SettingsSection.Connection) },
            )
            SettingsTabButton(
                label = stringResource(R.string.spacepro_settings_language),
                selected = state.settingsSection == SettingsSection.Language,
                onClick = { onSelectSection(SettingsSection.Language) },
            )
            SettingsTabButton(
                label = stringResource(R.string.spacepro_settings_spatial_hooks),
                selected = state.settingsSection == SettingsSection.SpatialHooks,
                onClick = { onSelectSection(SettingsSection.SpatialHooks) },
            )
            SettingsTabButton(
                label = stringResource(R.string.spacepro_settings_about),
                selected = state.settingsSection == SettingsSection.About,
                onClick = { onSelectSection(SettingsSection.About) },
            )
        }

        when (state.settingsSection) {
            SettingsSection.Connection -> ConnectionSettingsCard(
                state = state,
                onUpdateLink = onUpdateLink,
                onUpdateToken = onUpdateToken,
                onConnectHub = onConnectHub,
                onDisconnectHub = onDisconnectHub,
                onScanQr = onScanQr,
                onEnterDemo = onEnterDemo,
                onExitDemo = onExitDemo,
            )
            SettingsSection.Language -> LanguageSettingsCard(
                selectedTag = state.selectedLanguageTag,
                onSelectLanguage = onSelectLanguage,
            )
            SettingsSection.SpatialHooks -> SpatialHooksSettingsCard(
                onLaunchSystemQr = onLaunchSystemQr,
                onOpenVoiceOrb = onOpenVoiceOrb,
            )
            SettingsSection.About -> AboutSettingsCard()
        }
    }
}

@Composable
private fun SettingsTabButton(label: String, selected: Boolean, onClick: () -> Unit) {
    Button(
        onClick = onClick,
        size = ButtonDefaults.Small,
        colors = ButtonDefaults.buttonColors(
            containerColor = if (selected) PicoTheme.colorScheme.fillPrimary else PicoTheme.colorScheme.fillSecondary,
            contentColor = if (selected) PicoTheme.colorScheme.labelPrimaryLight else PicoTheme.colorScheme.labelPrimary,
        ),
    ) {
        Text(text = label, maxLines = 1)
    }
}

@Composable
private fun ConnectionSettingsCard(
    state: SpatialUiState,
    onUpdateLink: (String) -> Unit,
    onUpdateToken: (String) -> Unit,
    onConnectHub: () -> Unit,
    onDisconnectHub: () -> Unit,
    onScanQr: () -> Unit,
    onEnterDemo: () -> Unit,
    onExitDemo: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(20.dp))
            .background(SpatialAccents.NeutralSurface)
            .padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        val statusText = when (val mode = state.workspaceMode) {
            WorkspaceMode.Unpaired -> stringResource(R.string.spacepro_settings_not_connected)
            WorkspaceMode.Demo -> stringResource(R.string.spacepro_demo_banner)
            is WorkspaceMode.Live -> stringResource(R.string.spacepro_settings_connected_to, mode.hubAddress)
        }
        Text(
            text = statusText,
            style = PicoTheme.typography.bodyMediumMultiline,
            color = PicoTheme.colorScheme.labelPrimary,
        )

        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Button(onClick = onScanQr, size = ButtonDefaults.Regular) {
                Text(text = stringResource(R.string.spacepro_scan_qr_button), maxLines = 1)
            }
            if (state.workspaceMode == WorkspaceMode.Demo) {
                Button(onClick = onExitDemo, size = ButtonDefaults.Regular) {
                    Text(text = stringResource(R.string.spacepro_exit_demo), maxLines = 1)
                }
            } else {
                Button(onClick = onEnterDemo, size = ButtonDefaults.Regular) {
                    Text(text = stringResource(R.string.spacepro_try_demo), maxLines = 1)
                }
            }
            if (state.workspaceMode is WorkspaceMode.Live) {
                Button(
                    onClick = onDisconnectHub,
                    size = ButtonDefaults.Regular,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = SpatialAccents.DangerContainer,
                        contentColor = SpatialAccents.DangerRed,
                    ),
                ) {
                    Text(text = stringResource(R.string.spacepro_settings_disconnect), maxLines = 1)
                }
            }
        }

        Spacer(modifier = Modifier.height(4.dp))
        Text(
            text = stringResource(R.string.spacepro_settings_pair_link_label),
            style = PicoTheme.typography.labelMedium,
            color = PicoTheme.colorScheme.labelSecondary,
        )
        TextField(
            value = state.pairingLinkInput,
            onValueChange = onUpdateLink,
            modifier = Modifier.fillMaxWidth(),
            placeholder = { Text(text = stringResource(R.string.spacepro_settings_pair_link_placeholder)) },
            singleLine = true,
        )
        Text(
            text = stringResource(R.string.spacepro_settings_pair_token_label),
            style = PicoTheme.typography.labelMedium,
            color = PicoTheme.colorScheme.labelSecondary,
        )
        TextField(
            value = state.pairingTokenInput,
            onValueChange = onUpdateToken,
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
        )

        when (val status = state.pairingStatus) {
            PairingStatus.Idle -> Unit
            is PairingStatus.Connecting -> Text(
                text = stringResource(R.string.spacepro_connecting_badge),
                style = PicoTheme.typography.labelMedium,
                color = SpatialAccents.UnreadBlue,
            )
            is PairingStatus.Failed -> Text(
                text = if (status.message == "invalid_input") {
                    stringResource(R.string.spacepro_settings_pair_invalid)
                } else {
                    stringResource(R.string.spacepro_settings_pair_failed, status.message)
                },
                style = PicoTheme.typography.bodySmall,
                color = SpatialAccents.DangerRed,
            )
        }

        Button(
            onClick = onConnectHub,
            size = ButtonDefaults.Regular,
            colors = ButtonDefaults.buttonColors(
                containerColor = PicoTheme.colorScheme.fillPrimary,
                contentColor = PicoTheme.colorScheme.labelPrimaryLight,
            ),
        ) {
            Text(text = stringResource(R.string.spacepro_settings_pair_connect), maxLines = 1)
        }
    }
}

@Composable
private fun LanguageSettingsCard(
    selectedTag: String,
    onSelectLanguage: (String) -> Unit,
) {
    val options = listOf(
        SpatialLocale.SYSTEM to stringResource(R.string.spacepro_settings_lang_system),
        SpatialLocale.ZH_HANS to stringResource(R.string.spacepro_lang_zh_hans),
        SpatialLocale.EN to stringResource(R.string.spacepro_lang_en),
        SpatialLocale.JA to stringResource(R.string.spacepro_lang_ja),
    )
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(20.dp))
            .background(SpatialAccents.NeutralSurface)
            .padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            options.forEach { (tag, label) ->
                val isSelected = selectedTag == tag
                Button(
                    onClick = { onSelectLanguage(tag) },
                    size = ButtonDefaults.Regular,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = if (isSelected) PicoTheme.colorScheme.fillPrimary else PicoTheme.colorScheme.fillSecondary,
                        contentColor = if (isSelected) PicoTheme.colorScheme.labelPrimaryLight else PicoTheme.colorScheme.labelPrimary,
                    ),
                ) {
                    Text(text = label, maxLines = 1)
                }
            }
        }
    }
}

@Composable
private fun SpatialHooksSettingsCard(
    onLaunchSystemQr: () -> Unit,
    onOpenVoiceOrb: () -> Unit,
) {
    LazyColumn(
        modifier = Modifier
            .fillMaxSize()
            .clip(RoundedCornerShape(20.dp))
            .background(SpatialAccents.NeutralSurface)
            .padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            Text(
                text = stringResource(R.string.spacepro_settings_hooks_desc),
                style = PicoTheme.typography.bodyMediumMultiline,
                color = PicoTheme.colorScheme.labelSecondary,
            )
        }
        item {
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Button(onClick = onOpenVoiceOrb, size = ButtonDefaults.Regular) {
                    Text(text = stringResource(R.string.spacepro_settings_hooks_voice_orb), maxLines = 1)
                }
                Button(onClick = onLaunchSystemQr, size = ButtonDefaults.Regular) {
                    Text(text = stringResource(R.string.spacepro_settings_hooks_launch_qr), maxLines = 1)
                }
            }
        }
        items(PicoOsHooks.declaredFunctions, key = { it.id }) { spec ->
            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(
                    text = spec.id,
                    style = PicoTheme.typography.labelMedium,
                    color = PicoTheme.colorScheme.labelPrimary,
                )
                Text(
                    text = spec.action,
                    style = PicoTheme.typography.bodySmall,
                    color = PicoTheme.colorScheme.labelTertiary,
                )
            }
        }
    }
}

@Composable
private fun AboutSettingsCard() {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(20.dp))
            .background(SpatialAccents.NeutralSurface)
            .padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(
            text = stringResource(R.string.spacepro_app_name),
            style = PicoTheme.typography.titleLarge,
            color = PicoTheme.colorScheme.labelPrimary,
        )
        Text(
            text = stringResource(R.string.spacepro_settings_about_version, BuildConfig.VERSION_NAME),
            style = PicoTheme.typography.labelMedium,
            color = PicoTheme.colorScheme.labelSecondary,
        )
        Text(
            text = stringResource(R.string.spacepro_settings_about_desc),
            style = PicoTheme.typography.bodyMediumMultiline,
            color = PicoTheme.colorScheme.labelSecondary,
        )
    }
}
