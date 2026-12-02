package persona.spacepro.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.ButtonDefaults
import com.pico.spatial.ui.design.Icon
import com.pico.spatial.ui.design.IconButton
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.design.TextField
import com.pico.spatial.ui.design.TitleBar
import persona.core.contracts.Interaction
import persona.core.contracts.SessionKey
import persona.core.domain.answer.AnswerAction
import persona.core.domain.answer.AnswerDraft
import persona.spacepro.R
import persona.spacepro.hooks.PicoOsHooks
import persona.spacepro.state.SpatialUiState
import persona.spacepro.state.SubwindowMode
import persona.spacepro.state.SubwindowTab

/**
 * Attached right-hand companion `Subwindow` content (360dp wide, matching owner height,
 * native `Material.Regular` glass — do not double-wrap glass per PICO Subwindow guide / CE-001).
 */
@Composable
fun CompanionSubwindowContent(
    state: SpatialUiState,
    mode: SubwindowMode,
    onClose: () -> Unit,
    onSwitchTab: (SubwindowTab) -> Unit,
    onPopOutAgent: (SessionKey) -> Unit,
    onSendTerminalKeys: (SessionKey, List<String>, String) -> Unit,
    onUpdateDraft: (SessionKey, String) -> Unit,
    onSendMessage: (SessionKey, String) -> Unit,
    onToggleToolGroup: (String) -> Unit,
    onMarkPlanRead: (String) -> Unit,
    onResolveInteraction: (Interaction, AnswerAction, AnswerDraft) -> Unit,
    onLaunchSystemQr: () -> Unit,
    onOpenVoiceOrb: () -> Unit,
) {
    Column(modifier = Modifier.fillMaxSize()) {
        when (mode) {
            SubwindowMode.None -> Unit
            is SubwindowMode.AgentInspector -> AgentInspectorSubwindow(
                state = state,
                mode = mode,
                onClose = onClose,
                onSwitchTab = onSwitchTab,
                onPopOutAgent = onPopOutAgent,
                onSendTerminalKeys = onSendTerminalKeys,
                onUpdateDraft = onUpdateDraft,
                onSendMessage = onSendMessage,
                onToggleToolGroup = onToggleToolGroup,
                onMarkPlanRead = onMarkPlanRead,
                onResolveInteraction = onResolveInteraction,
            )
            is SubwindowMode.NeedsYouReviewer -> NeedsYouSubwindow(
                state = state,
                focusedId = mode.interactionId,
                onClose = onClose,
                onMarkPlanRead = onMarkPlanRead,
                onResolveInteraction = onResolveInteraction,
            )
            SubwindowMode.PicoHooks -> PicoHooksSubwindow(
                onClose = onClose,
                onLaunchSystemQr = onLaunchSystemQr,
                onOpenVoiceOrb = onOpenVoiceOrb,
            )
        }
    }
}

@Composable
private fun ColumnScope.AgentInspectorSubwindow(
    state: SpatialUiState,
    mode: SubwindowMode.AgentInspector,
    onClose: () -> Unit,
    onSwitchTab: (SubwindowTab) -> Unit,
    onPopOutAgent: (SessionKey) -> Unit,
    onSendTerminalKeys: (SessionKey, List<String>, String) -> Unit,
    onUpdateDraft: (SessionKey, String) -> Unit,
    onSendMessage: (SessionKey, String) -> Unit,
    onToggleToolGroup: (String) -> Unit,
    onMarkPlanRead: (String) -> Unit,
    onResolveInteraction: (Interaction, AnswerAction, AnswerDraft) -> Unit,
) {
    val session = state.sessions.firstOrNull { it.key == mode.sessionKey }
    TitleBar(
        title = {
            Text(
                text = session?.displayTitle ?: mode.sessionKey.sessionId.take(8),
                maxLines = 1,
            )
        },
        leadingActions = {
            IconButton(onClick = onClose, modifier = Modifier.size(40.dp)) {
                Icon(
                    painter = painterResource(R.drawable.ic_spacepro_close),
                    contentDescription = stringResource(R.string.spacepro_close),
                    modifier = Modifier.size(18.dp),
                )
            }
        },
        trailingActions = {
            IconButton(onClick = { onPopOutAgent(mode.sessionKey) }, modifier = Modifier.size(40.dp)) {
                Icon(
                    painter = painterResource(R.drawable.ic_spacepro_popout),
                    contentDescription = stringResource(R.string.spacepro_popout_window),
                    modifier = Modifier.size(18.dp),
                )
            }
        },
    )

    Row(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 20.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        SubwindowTabChip(
            label = stringResource(R.string.spacepro_subwindow_terminal_tab),
            selected = mode.tab == SubwindowTab.Terminal,
            onClick = { onSwitchTab(SubwindowTab.Terminal) },
        )
        SubwindowTabChip(
            label = stringResource(R.string.spacepro_subwindow_chat_tab),
            selected = mode.tab == SubwindowTab.Chat,
            onClick = { onSwitchTab(SubwindowTab.Chat) },
        )
        SubwindowTabChip(
            label = stringResource(R.string.spacepro_subwindow_approvals_tab),
            selected = mode.tab == SubwindowTab.Approvals,
            onClick = { onSwitchTab(SubwindowTab.Approvals) },
        )
    }

    Spacer(modifier = Modifier.height(10.dp))
    Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
        when (mode.tab) {
            SubwindowTab.Terminal -> LiveTerminalPanel(
                sessionKey = mode.sessionKey,
                state = state,
                onSendTerminalKeys = onSendTerminalKeys,
            )
            SubwindowTab.Chat -> if (session != null) {
                ConversationPane(
                    session = session,
                    state = state,
                    composerPlaceholder = stringResource(R.string.spacepro_agent_composer_placeholder),
                    onUpdateDraft = onUpdateDraft,
                    onSendMessage = onSendMessage,
                    onToggleToolGroup = onToggleToolGroup,
                )
            }
            SubwindowTab.Approvals -> {
                val sessionCards = state.actionableInteractions.filter { it.sessionKey == mode.sessionKey }
                PendingApprovalList(
                    interactions = sessionCards,
                    reviewedPlanIds = state.reviewedPlanIds,
                    onMarkPlanRead = onMarkPlanRead,
                    onResolve = onResolveInteraction,
                )
            }
        }
    }
}

@Composable
private fun SubwindowTabChip(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
) {
    Button(
        onClick = onClick,
        size = ButtonDefaults.Min,
        colors = ButtonDefaults.buttonColors(
            containerColor = if (selected) PicoTheme.colorScheme.fillPrimary else PicoTheme.colorScheme.fillSecondary,
            contentColor = if (selected) PicoTheme.colorScheme.labelPrimaryLight else PicoTheme.colorScheme.labelPrimary,
        ),
    ) {
        Text(text = label, maxLines = 1)
    }
}

@Composable
fun LiveTerminalPanel(
    sessionKey: SessionKey,
    state: SpatialUiState,
    onSendTerminalKeys: (SessionKey, List<String>, String) -> Unit,
) {
    val snapshot = state.terminalSnapshots[sessionKey]
    var cmdInput by remember(sessionKey) { mutableStateOf("") }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(start = 20.dp, end = 20.dp, bottom = 20.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Text(
            text = stringResource(
                if (snapshot?.isLive == true) R.string.spacepro_terminal_live else R.string.spacepro_terminal_demo,
            ),
            style = PicoTheme.typography.labelMedium,
            color = if (snapshot?.isLive == true) SpatialAccents.WorkingGreen else SpatialAccents.UnreadBlue,
        )

        LazyColumn(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .clip(RoundedCornerShape(14.dp))
                .background(SpatialAccents.TerminalSurface)
                .padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            val lines = snapshot?.lines.orEmpty()
            items(lines.indices.toList()) { idx ->
                val line = lines[idx]
                Text(
                    text = line,
                    style = PicoTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                    color = if (line.startsWith("$")) SpatialAccents.TerminalPrompt else SpatialAccents.TerminalText,
                )
            }
        }

        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Button(
                onClick = { onSendTerminalKeys(sessionKey, listOf("Enter"), "") },
                size = ButtonDefaults.Min,
            ) { Text(text = stringResource(R.string.spacepro_key_enter), maxLines = 1) }
            Button(
                onClick = { onSendTerminalKeys(sessionKey, listOf("Tab"), "") },
                size = ButtonDefaults.Min,
            ) { Text(text = stringResource(R.string.spacepro_key_tab), maxLines = 1) }
            Button(
                onClick = { onSendTerminalKeys(sessionKey, listOf("Escape"), "") },
                size = ButtonDefaults.Min,
            ) { Text(text = stringResource(R.string.spacepro_key_esc), maxLines = 1) }
            Button(
                onClick = { onSendTerminalKeys(sessionKey, listOf("C-c"), "") },
                size = ButtonDefaults.Min,
            ) { Text(text = stringResource(R.string.spacepro_key_ctrl_c), maxLines = 1) }
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            TextField(
                value = cmdInput,
                onValueChange = { cmdInput = it },
                modifier = Modifier.weight(1f),
                placeholder = { Text(text = stringResource(R.string.spacepro_terminal_send_hint)) },
                singleLine = true,
            )
            Button(
                onClick = {
                    val trimmed = cmdInput.trim()
                    if (trimmed.isNotEmpty()) {
                        onSendTerminalKeys(sessionKey, listOf("Enter"), trimmed)
                        cmdInput = ""
                    }
                },
                size = ButtonDefaults.Small,
            ) {
                Text(text = stringResource(R.string.spacepro_send), maxLines = 1)
            }
        }
    }
}

@Composable
private fun NeedsYouSubwindow(
    state: SpatialUiState,
    focusedId: String?,
    onClose: () -> Unit,
    onMarkPlanRead: (String) -> Unit,
    onResolveInteraction: (Interaction, AnswerAction, AnswerDraft) -> Unit,
) {
    TitleBar(
        title = { Text(text = stringResource(R.string.spacepro_pending_requests_title), maxLines = 1) },
        leadingActions = {
            IconButton(onClick = onClose, modifier = Modifier.size(40.dp)) {
                Icon(
                    painter = painterResource(R.drawable.ic_spacepro_close),
                    contentDescription = stringResource(R.string.spacepro_close),
                    modifier = Modifier.size(18.dp),
                )
            }
        },
    )
    val ordered = remember(state.actionableInteractions, focusedId) {
        if (focusedId == null) state.actionableInteractions
        else state.actionableInteractions.sortedByDescending { it.id == focusedId }
    }
    PendingApprovalList(
        interactions = ordered,
        reviewedPlanIds = state.reviewedPlanIds,
        onMarkPlanRead = onMarkPlanRead,
        onResolve = onResolveInteraction,
    )
}

@Composable
fun PendingApprovalList(
    interactions: List<Interaction>,
    reviewedPlanIds: Set<String>,
    onMarkPlanRead: (String) -> Unit,
    onResolve: (Interaction, AnswerAction, AnswerDraft) -> Unit,
) {
    if (interactions.isEmpty()) {
        Box(modifier = Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
            Text(
                text = stringResource(R.string.spacepro_no_pending_requests),
                style = PicoTheme.typography.bodyMediumMultiline,
                color = PicoTheme.colorScheme.labelSecondary,
            )
        }
        return
    }
    LazyColumn(
        modifier = Modifier.fillMaxSize().padding(start = 20.dp, end = 20.dp, bottom = 20.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        items(interactions, key = { it.id }) { interaction ->
            ApprovalCard(
                interaction = interaction,
                planReviewed = interaction.id in reviewedPlanIds,
                onMarkPlanRead = { onMarkPlanRead(interaction.id) },
                onResolve = { action, draft -> onResolve(interaction, action, draft) },
            )
        }
    }
}

@Composable
private fun ApprovalCard(
    interaction: Interaction,
    planReviewed: Boolean,
    onMarkPlanRead: () -> Unit,
    onResolve: (AnswerAction, AnswerDraft) -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(16.dp))
            .background(SpatialAccents.NeutralSurface)
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = interactionKindLabel(interaction.kind),
                style = PicoTheme.typography.labelMedium,
                color = SpatialAccents.AttentionAmber,
            )
            interaction.sessionTitle?.takeIf(String::isNotBlank)?.let { title ->
                Text(
                    text = title,
                    style = PicoTheme.typography.labelSmall,
                    color = PicoTheme.colorScheme.labelTertiary,
                    maxLines = 1,
                )
            }
        }

        val summaryText = interaction.summary
            ?: interaction.plan?.take(360)
            ?: interaction.questions?.firstOrNull()?.question
            ?: interaction.dialog?.question
            ?: interaction.toolName.orEmpty()
        if (summaryText.isNotBlank()) {
            Text(
                text = summaryText,
                style = PicoTheme.typography.bodyMediumMultiline,
                color = PicoTheme.colorScheme.labelPrimary,
            )
        }

        when (interaction.kind) {
            "permission" -> Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = { onResolve(AnswerAction.Allow, AnswerDraft()) },
                    size = ButtonDefaults.Small,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = PicoTheme.colorScheme.fillPrimary,
                        contentColor = PicoTheme.colorScheme.labelPrimaryLight,
                    ),
                ) { Text(text = stringResource(R.string.spacepro_allow), maxLines = 1) }

                if (interaction.alwaysHonored != false) {
                    Button(
                        onClick = { onResolve(AnswerAction.Always, AnswerDraft()) },
                        size = ButtonDefaults.Small,
                    ) { Text(text = stringResource(R.string.spacepro_always_allow), maxLines = 1) }
                }

                Button(
                    onClick = { onResolve(AnswerAction.Deny, AnswerDraft()) },
                    size = ButtonDefaults.Small,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = PicoTheme.colorScheme.fillTertiary,
                        contentColor = PicoTheme.colorScheme.labelPrimary,
                    ),
                ) { Text(text = stringResource(R.string.spacepro_deny), maxLines = 1) }
            }

            "plan" -> Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (!planReviewed) {
                    Button(
                        onClick = onMarkPlanRead,
                        size = ButtonDefaults.Small,
                    ) { Text(text = stringResource(R.string.spacepro_plan_mark_read), maxLines = 1) }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        onClick = { onResolve(AnswerAction.ApproveAll, AnswerDraft()) },
                        enabled = planReviewed,
                        size = ButtonDefaults.Small,
                        colors = ButtonDefaults.buttonColors(
                            containerColor = PicoTheme.colorScheme.fillPrimary,
                            contentColor = PicoTheme.colorScheme.labelPrimaryLight,
                        ),
                    ) { Text(text = stringResource(R.string.spacepro_approve), maxLines = 1) }
                    Button(
                        onClick = { onResolve(AnswerAction.Reject, AnswerDraft()) },
                        size = ButtonDefaults.Small,
                    ) { Text(text = stringResource(R.string.spacepro_deny), maxLines = 1) }
                }
            }

            "question" -> {
                val question = interaction.questions?.firstOrNull()
                if (question != null) {
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        question.options.take(4).forEach { opt ->
                            Button(
                                onClick = {
                                    onResolve(
                                        AnswerAction.Submit,
                                        AnswerDraft(picks = mapOf(question.question to setOf(opt.label))),
                                    )
                                },
                                size = ButtonDefaults.Small,
                            ) { Text(text = opt.label, maxLines = 1) }
                        }
                    }
                }
            }

            "screen" -> {
                val dialog = interaction.dialog
                if (dialog != null) {
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        dialog.options.take(4).forEach { opt ->
                            Button(
                                onClick = {
                                    onResolve(
                                        AnswerAction.ScreenOption,
                                        AnswerDraft(option = opt.key),
                                    )
                                },
                                size = ButtonDefaults.Small,
                            ) { Text(text = opt.label, maxLines = 1) }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun PicoHooksSubwindow(
    onClose: () -> Unit,
    onLaunchSystemQr: () -> Unit,
    onOpenVoiceOrb: () -> Unit,
) {
    TitleBar(
        title = { Text(text = stringResource(R.string.spacepro_settings_spatial_hooks), maxLines = 1) },
        leadingActions = {
            IconButton(onClick = onClose, modifier = Modifier.size(40.dp)) {
                Icon(
                    painter = painterResource(R.drawable.ic_spacepro_close),
                    contentDescription = stringResource(R.string.spacepro_close),
                    modifier = Modifier.size(18.dp),
                )
            }
        },
    )
    LazyColumn(
        modifier = Modifier.fillMaxSize().padding(start = 20.dp, end = 20.dp, bottom = 20.dp),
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
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = onOpenVoiceOrb, size = ButtonDefaults.Regular) {
                    Text(text = stringResource(R.string.spacepro_settings_hooks_voice_orb), maxLines = 1)
                }
                Button(onClick = onLaunchSystemQr, size = ButtonDefaults.Regular) {
                    Text(text = stringResource(R.string.spacepro_settings_hooks_launch_qr), maxLines = 1)
                }
            }
        }
        item {
            Text(
                text = stringResource(R.string.spacepro_settings_hooks_contract_title),
                style = PicoTheme.typography.titleSmall,
                color = PicoTheme.colorScheme.labelPrimary,
            )
        }
        items(PicoOsHooks.declaredFunctions, key = { it.id }) { fn ->
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(SpatialAccents.NeutralSurface)
                    .padding(12.dp),
                verticalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                Text(
                    text = fn.id,
                    style = PicoTheme.typography.labelMedium,
                    color = PicoTheme.colorScheme.labelPrimary,
                )
                Text(
                    text = fn.action,
                    style = PicoTheme.typography.bodySmall,
                    color = PicoTheme.colorScheme.labelTertiary,
                )
            }
        }
    }
}
