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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.ButtonDefaults
import com.pico.spatial.ui.design.Chip
import com.pico.spatial.ui.design.Icon
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.foundation.hover.spatialHoverEffect
import persona.core.contracts.Machine
import persona.core.contracts.Session
import persona.core.contracts.SessionKey
import persona.spacepro.R
import persona.spacepro.state.AgentQuickFilter
import persona.spacepro.state.SpatialUiState
import persona.spacepro.state.WorkspaceMode

/**
 * Agents workspace (Super Rule 4): designed for people collaborating directly with Claude Code,
 * Codex, Orca, and herdr. Launches live companion Subwindows, detached Agent WindowContainers,
 * and floating spatial Remote Screen windows.
 */
@Composable
fun AgentsPane(
    state: SpatialUiState,
    onSelectFilter: (AgentQuickFilter) -> Unit,
    onInspectSession: (SessionKey) -> Unit,
    onPopOutSession: (SessionKey) -> Unit,
    onOpenRemoteScreen: (Machine) -> Unit,
    onEnterDemo: () -> Unit,
) {
    if (state.workspaceMode == WorkspaceMode.Unpaired) {
        Box(modifier = Modifier.fillMaxSize().padding(32.dp), contentAlignment = Alignment.Center) {
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(16.dp),
            ) {
                Text(
                    text = stringResource(R.string.spacepro_no_agents),
                    style = PicoTheme.typography.titleMedium,
                    color = PicoTheme.colorScheme.labelSecondary,
                )
                Button(onClick = onEnterDemo, size = ButtonDefaults.Regular) {
                    Text(text = stringResource(R.string.spacepro_try_demo), maxLines = 1)
                }
            }
        }
        return
    }

    val machineLookup = state.machines.associateBy { it.id }
    val sessions = state.filteredAgentSessions

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(start = 28.dp, end = 28.dp, bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            FilterChipButton(
                label = stringResource(R.string.spacepro_filter_all),
                selected = state.agentFilter == AgentQuickFilter.All,
                onClick = { onSelectFilter(AgentQuickFilter.All) },
            )
            FilterChipButton(
                label = stringResource(R.string.spacepro_filter_needs_you),
                selected = state.agentFilter == AgentQuickFilter.NeedsYou,
                onClick = { onSelectFilter(AgentQuickFilter.NeedsYou) },
            )
            FilterChipButton(
                label = stringResource(R.string.spacepro_filter_working),
                selected = state.agentFilter == AgentQuickFilter.Working,
                onClick = { onSelectFilter(AgentQuickFilter.Working) },
            )
            Spacer(modifier = Modifier.weight(1f))
            Text(
                text = stringResource(R.string.spacepro_sessions_count, sessions.size),
                style = PicoTheme.typography.labelMedium,
                color = PicoTheme.colorScheme.labelTertiary,
            )
        }

        if (sessions.isEmpty()) {
            Box(modifier = Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
                Text(
                    text = stringResource(R.string.spacepro_no_agents),
                    style = PicoTheme.typography.bodyLarge,
                    color = PicoTheme.colorScheme.labelSecondary,
                )
            }
        } else {
            LazyColumn(
                modifier = Modifier.weight(1f).fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                items(sessions, key = { it.key.path }) { session ->
                    val machine = machineLookup[session.machineId]
                    AgentSessionCard(
                        session = session,
                        machine = machine,
                        selected = state.selectedAgentSessionKey == session.key,
                        onInspect = { onInspectSession(session.key) },
                        onPopOut = { onPopOutSession(session.key) },
                        onOpenRemoteScreen = machine?.let { m -> { onOpenRemoteScreen(m) } },
                    )
                }
            }
        }
    }
}

@Composable
private fun FilterChipButton(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
) {
    Chip(
        label = { Text(text = label, maxLines = 1) },
        onClick = onClick,
        modifier = if (selected) {
            Modifier.clip(RoundedCornerShape(20.dp)).background(PicoTheme.colorScheme.fillSecondary)
        } else {
            Modifier
        },
    )
}

@Composable
private fun AgentSessionCard(
    session: Session,
    machine: Machine?,
    selected: Boolean,
    onInspect: () -> Unit,
    onPopOut: () -> Unit,
    onOpenRemoteScreen: (() -> Unit)?,
) {
    val stateColor = agentStateColor(session.foldedState)
    val surfaceColor = if (selected) PicoTheme.colorScheme.fillSecondary else SpatialAccents.NeutralSurface

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(18.dp))
            .background(surfaceColor)
            .spatialHoverEffect()
            .clickable(onClick = onInspect)
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(10.dp)
                    .clip(CircleShape)
                    .background(stateColor),
            )
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(
                    text = session.displayTitle,
                    style = PicoTheme.typography.titleMedium,
                    color = PicoTheme.colorScheme.labelPrimary,
                    maxLines = 1,
                )
                val subtitle = listOfNotNull(
                    machine?.displayName,
                    session.agentLabel.takeIf(String::isNotBlank),
                    session.folderName.takeIf(String::isNotBlank),
                ).joinToString(" · ")
                if (subtitle.isNotEmpty()) {
                    Text(
                        text = subtitle,
                        style = PicoTheme.typography.bodySmall,
                        color = PicoTheme.colorScheme.labelTertiary,
                        maxLines = 1,
                    )
                }
            }
            Text(
                text = stringResource(agentStateLabelRes(session.foldedState)),
                style = PicoTheme.typography.labelMedium,
                color = stateColor,
                maxLines = 1,
            )
        }

        val preview = session.reasonPreview ?: session.lastText?.trim()?.take(140)
        if (!preview.isNullOrBlank()) {
            Text(
                text = preview,
                style = PicoTheme.typography.bodyMedium,
                color = PicoTheme.colorScheme.labelSecondary,
                maxLines = 2,
            )
        }

        Row(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Button(
                onClick = onInspect,
                size = ButtonDefaults.Small,
                colors = ButtonDefaults.buttonColors(
                    containerColor = PicoTheme.colorScheme.fillPrimary,
                    contentColor = PicoTheme.colorScheme.labelPrimaryLight,
                ),
            ) {
                Text(text = stringResource(R.string.spacepro_inspect_subwindow), maxLines = 1)
            }
            Button(
                onClick = onPopOut,
                size = ButtonDefaults.Small,
                leadingIcon = {
                    Icon(
                        painter = painterResource(R.drawable.ic_spacepro_popout),
                        contentDescription = null,
                        modifier = Modifier.size(16.dp),
                    )
                },
            ) {
                Text(text = stringResource(R.string.spacepro_popout_window), maxLines = 1)
            }
            if (onOpenRemoteScreen != null) {
                Button(
                    onClick = onOpenRemoteScreen,
                    size = ButtonDefaults.Small,
                    leadingIcon = {
                        Icon(
                            painter = painterResource(R.drawable.ic_spacepro_screen),
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                        )
                    },
                ) {
                    Text(text = stringResource(R.string.spacepro_open_remote_screen), maxLines = 1)
                }
            }
        }
    }
}
