package persona.spacepro.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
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
import com.pico.spatial.ui.design.TextField
import com.pico.spatial.ui.foundation.hover.spatialHoverEffect
import persona.core.contracts.Session
import persona.core.contracts.SessionKey
import persona.spacepro.R
import persona.spacepro.state.OptimisticStatus
import persona.spacepro.state.SpatialUiState
import persona.spacepro.state.TranscriptRow
import persona.spacepro.state.WorkspaceMode
import persona.spacepro.state.projectTranscriptRows

/**
 * Everyday-first Assistant experience (Super Rule 4):
 * plain language, collapsed-by-default tool execution (Super Rule 2), instant local Processing feedback (Super Rule 5),
 * and one-tap Demo Mode / Headset Camera QR Pairing when unpaired.
 */
@Composable
fun AssistantPane(
    state: SpatialUiState,
    onEnterDemo: () -> Unit,
    onScanQr: () -> Unit,
    onOpenManualPairing: () -> Unit,
    onUpdateDraft: (SessionKey, String) -> Unit,
    onSendMessage: (SessionKey, String) -> Unit,
    onToggleToolGroup: (String) -> Unit,
) {
    if (state.workspaceMode == WorkspaceMode.Unpaired) {
        UnpairedWelcomeCard(
            onEnterDemo = onEnterDemo,
            onScanQr = onScanQr,
            onOpenManualPairing = onOpenManualPairing,
        )
        return
    }

    val activeSession = state.activeAssistantSession
    if (activeSession == null) {
        Box(modifier = Modifier.fillMaxSize().padding(32.dp), contentAlignment = Alignment.Center) {
            Text(
                text = stringResource(R.string.spacepro_empty_chat),
                style = PicoTheme.typography.bodyLargeMultiline,
                color = PicoTheme.colorScheme.labelSecondary,
            )
        }
        return
    }

    ConversationPane(
        session = activeSession,
        state = state,
        composerPlaceholder = stringResource(R.string.spacepro_composer_placeholder),
        onUpdateDraft = onUpdateDraft,
        onSendMessage = onSendMessage,
        onToggleToolGroup = onToggleToolGroup,
    )
}

@Composable
private fun UnpairedWelcomeCard(
    onEnterDemo: () -> Unit,
    onScanQr: () -> Unit,
    onOpenManualPairing: () -> Unit,
) {
    Box(
        modifier = Modifier.fillMaxSize().padding(32.dp),
        contentAlignment = Alignment.Center,
    ) {
        Column(
            modifier = Modifier
                .widthIn(max = 580.dp)
                .clip(RoundedCornerShape(24.dp))
                .background(SpatialAccents.NeutralSurface)
                .padding(32.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text(
                text = stringResource(R.string.spacepro_welcome_title),
                style = PicoTheme.typography.displaySmall,
                color = PicoTheme.colorScheme.labelPrimary,
            )
            Text(
                text = stringResource(R.string.spacepro_welcome_subtitle),
                style = PicoTheme.typography.bodyLargeMultiline,
                color = PicoTheme.colorScheme.labelSecondary,
            )
            Spacer(modifier = Modifier.height(4.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Button(
                    onClick = onEnterDemo,
                    size = ButtonDefaults.Regular,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = PicoTheme.colorScheme.fillPrimary,
                        contentColor = PicoTheme.colorScheme.labelPrimaryLight,
                    ),
                ) {
                    Text(text = stringResource(R.string.spacepro_try_demo), maxLines = 1)
                }
                Button(
                    onClick = onScanQr,
                    size = ButtonDefaults.Regular,
                    leadingIcon = {
                        Icon(
                            painter = painterResource(R.drawable.ic_spacepro_qr),
                            contentDescription = null,
                            modifier = Modifier.size(18.dp),
                        )
                    },
                ) {
                    Text(text = stringResource(R.string.spacepro_scan_qr_button), maxLines = 1)
                }
            }
            Button(
                onClick = onOpenManualPairing,
                size = ButtonDefaults.Small,
                colors = ButtonDefaults.buttonColors(
                    containerColor = PicoTheme.colorScheme.fillSecondary,
                    contentColor = PicoTheme.colorScheme.labelPrimary,
                ),
            ) {
                Text(text = stringResource(R.string.spacepro_connect_link_button), maxLines = 1)
            }
        }
    }
}

@Composable
fun ConversationPane(
    session: Session,
    state: SpatialUiState,
    composerPlaceholder: String,
    onUpdateDraft: (SessionKey, String) -> Unit,
    onSendMessage: (SessionKey, String) -> Unit,
    onToggleToolGroup: (String) -> Unit,
) {
    val rawItems = state.itemsBySession[session.key].orEmpty()
    val optimistic = state.optimisticMessages[session.key].orEmpty()
    val rows = remember(rawItems, optimistic) { projectTranscriptRows(rawItems, optimistic) }
    val draft = state.drafts[session.key].orEmpty()

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(start = 28.dp, end = 28.dp, bottom = 24.dp),
    ) {
        if (rows.isEmpty()) {
            Box(
                modifier = Modifier.weight(1f).fillMaxWidth(),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    text = stringResource(R.string.spacepro_empty_chat),
                    style = PicoTheme.typography.bodyLargeMultiline,
                    color = PicoTheme.colorScheme.labelSecondary,
                )
            }
        } else {
            LazyColumn(
                modifier = Modifier.weight(1f).fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                items(rows, key = { it.stableId }) { row ->
                    when (row) {
                        is TranscriptRow.MessageRow -> ChatBubbleRow(row)
                        is TranscriptRow.ToolGroupRow -> CollapsedToolsRow(
                            row = row,
                            expanded = row.stableId in state.expandedToolGroups,
                            onToggle = { onToggleToolGroup(row.stableId) },
                        )
                    }
                }
            }
        }

        Spacer(modifier = Modifier.height(12.dp))
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            TextField(
                value = draft,
                onValueChange = { onUpdateDraft(session.key, it) },
                modifier = Modifier.weight(1f),
                placeholder = { Text(text = composerPlaceholder) },
                singleLine = true,
            )
            Button(
                onClick = { onSendMessage(session.key, draft) },
                enabled = draft.isNotBlank(),
                size = ButtonDefaults.Regular,
                leadingIcon = {
                    Icon(
                        painter = painterResource(R.drawable.ic_spacepro_send),
                        contentDescription = null,
                        modifier = Modifier.size(18.dp),
                    )
                },
            ) {
                Text(text = stringResource(R.string.spacepro_send), maxLines = 1)
            }
        }
    }
}

@Composable
private fun ChatBubbleRow(row: TranscriptRow.MessageRow) {
    val alignment = if (row.isUser) Alignment.End else Alignment.Start
    val surfaceColor = if (row.isUser) SpatialAccents.UserBubbleSurface else SpatialAccents.NeutralSurface

    Column(
        modifier = Modifier.fillMaxWidth(),
        horizontalAlignment = alignment,
    ) {
        Column(
            modifier = Modifier
                .widthIn(max = 680.dp)
                .clip(RoundedCornerShape(18.dp))
                .background(surfaceColor)
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(
                text = row.text,
                style = PicoTheme.typography.bodyLargeMultiline,
                color = PicoTheme.colorScheme.labelPrimary,
            )
            row.optimisticStatus?.let { status ->
                val statusRes = when (status) {
                    OptimisticStatus.Processing -> R.string.spacepro_processing
                    OptimisticStatus.Delivered -> R.string.spacepro_delivered
                    OptimisticStatus.Failed -> R.string.spacepro_failed_to_send
                }
                val statusColor = when (status) {
                    OptimisticStatus.Processing -> SpatialAccents.AttentionAmber
                    OptimisticStatus.Delivered -> PicoTheme.colorScheme.labelTertiary
                    OptimisticStatus.Failed -> SpatialAccents.DangerRed
                }
                Text(
                    text = stringResource(statusRes),
                    style = PicoTheme.typography.labelSmall,
                    color = statusColor,
                )
            }
        }
    }
}

/** Super Rule 2: collapsed by default into one expandable summary line; manual inspection always available. */
@Composable
private fun CollapsedToolsRow(
    row: TranscriptRow.ToolGroupRow,
    expanded: Boolean,
    onToggle: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(PicoTheme.colorScheme.fillTertiary)
            .spatialHoverEffect()
            .clickable(onClick = onToggle)
            .padding(horizontal = 14.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        val label = if (expanded) {
            stringResource(R.string.spacepro_tools_summary_expanded, row.steps.size)
        } else {
            stringResource(R.string.spacepro_tools_summary_collapsed, row.steps.size)
        }
        Text(
            text = label,
            style = PicoTheme.typography.labelMedium,
            color = PicoTheme.colorScheme.labelSecondary,
        )
        if (expanded) {
            row.steps.forEach { step ->
                Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(
                        text = step.name,
                        style = PicoTheme.typography.labelSmall,
                        color = if (step.isError) SpatialAccents.DangerRed else PicoTheme.colorScheme.labelPrimary,
                    )
                    if (step.detail.isNotBlank()) {
                        Text(
                            text = step.detail,
                            style = PicoTheme.typography.bodySmall,
                            color = PicoTheme.colorScheme.labelSecondary,
                        )
                    }
                }
            }
        }
    }
}
