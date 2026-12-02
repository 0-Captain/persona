package persona.spacepro.state

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put
import persona.core.contracts.Endpoint
import persona.core.contracts.HubScope
import persona.core.contracts.Interaction
import persona.core.contracts.InteractionEvent
import persona.core.contracts.InteractionResolvedEvent
import persona.core.contracts.Item
import persona.core.contracts.ItemsEvent
import persona.core.contracts.Machine
import persona.core.contracts.MachinesEvent
import persona.core.contracts.Session
import persona.core.contracts.SessionKey
import persona.core.contracts.SessionsEvent
import persona.core.contracts.TerminalEvent
import persona.core.contracts.api.ChatTransport
import persona.core.contracts.api.ConnectionState
import persona.core.contracts.api.HubConnection
import persona.core.contracts.api.ItemsQuery
import persona.core.contracts.api.MessageRequest
import persona.core.contracts.api.MessageTransport
import persona.core.contracts.api.MessageTransportResult
import persona.core.contracts.api.TerminalSize
import persona.core.demo.DemoHub
import persona.core.demo.fromAssets
import persona.core.domain.answer.AnswerAction
import persona.core.domain.answer.AnswerBuilder
import persona.core.domain.answer.AnswerContext
import persona.core.domain.answer.AnswerDraft
import persona.core.hub.HttpMessageTransport
import persona.core.hub.HubChatTransport
import persona.core.hub.HubConnectionConfig
import persona.core.hub.HubNetwork
import persona.core.hub.HubPairingClient
import persona.core.hub.HubTerminalTransport
import persona.core.hub.OkHttpHubConnection
import persona.core.terminal.ScrollbackGrid
import persona.core.terminal.TerminalText
import persona.spacepro.BuildConfig
import persona.spacepro.hooks.PicoOsHooks
import persona.spacepro.i18n.SpatialLocale
import persona.spacepro.pairing.PairingInputParser
import persona.spacepro.pairing.QrPairingScanActivity
import java.util.UUID

/**
 * Single state holder coordinating Persona's native PICO Space Pro multi-window cockpit.
 * Reuses Persona's real `:core:contracts`, `:core:domain`, `:core:hub`, `:core:demo`, and `:core:terminal`.
 */
class SpatialAppController(
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
) {
    private val _state = MutableStateFlow(SpatialUiState())
    val state: StateFlow<SpatialUiState> = _state.asStateFlow()

    private var activeDemoHub: DemoHub? = null
    private var activeLiveConnection: OkHttpHubConnection? = null
    private var activeChatTransport: ChatTransport? = null
    private var activeMessageTransport: MessageTransport? = null
    private var activeTerminalTransport: HubTerminalTransport? = null
    private var activeHubScope: HubScope? = null
    private var activeHubUrl: String? = null
    private var activeToken: String? = null
    private var activeFingerprint: String? = null
    private var eventCollectorJob: Job? = null
    private var noticeCollectorJob: Job? = null
    private var connectionStateJob: Job? = null
    private val terminalGridsLock = Any()
    private val terminalGrids = mutableMapOf<SessionKey, ScrollbackGrid>()

    fun bootstrap(context: Context) {
        val savedLang = SpatialLocale.loadSavedSelection(context)
        _state.update { it.copy(selectedLanguageTag = savedLang) }
        restoreSavedHubIfPresent(context)
    }

    fun selectPrimaryDestination(destination: PrimaryDestination) {
        _state.update { it.copy(primaryDestination = destination, settingsOpen = false) }
    }

    fun openSettings(section: SettingsSection = SettingsSection.Connection) {
        _state.update { it.copy(settingsOpen = true, settingsSection = section) }
    }

    fun closeSettings() {
        _state.update { it.copy(settingsOpen = false) }
    }

    fun selectSettingsSection(section: SettingsSection) {
        _state.update { it.copy(settingsSection = section) }
    }

    fun openManualPairingSettings() {
        _state.update { it.copy(settingsOpen = true, settingsSection = SettingsSection.Connection) }
    }

    fun updatePairingLinkInput(value: String) {
        _state.update { it.copy(pairingLinkInput = value, pairingStatus = PairingStatus.Idle) }
    }

    fun updatePairingTokenInput(value: String) {
        _state.update { it.copy(pairingTokenInput = value, pairingStatus = PairingStatus.Idle) }
    }

    fun setLanguageSelection(context: Context, tag: String) {
        SpatialLocale.saveSelection(context, tag)
        _state.update { it.copy(selectedLanguageTag = tag) }
        if (_state.value.workspaceMode == WorkspaceMode.Demo) {
            enterDemo(SpatialLocale.wrapContext(context, tag))
        }
    }

    fun dismissBannerNotice() {
        _state.update { it.copy(bannerNotice = null) }
    }

    fun selectAssistantSession(sessionKey: SessionKey) {
        _state.update { it.copy(selectedAssistantSessionKey = sessionKey, settingsOpen = false) }
        loadSessionItems(sessionKey)
    }

    fun selectMachineFilter(machineId: String?) {
        _state.update { it.copy(selectedMachineFilterId = machineId) }
    }

    fun selectAgentFilter(filter: AgentQuickFilter) {
        _state.update { it.copy(agentFilter = filter) }
    }

    fun updateDraft(sessionKey: SessionKey, draft: String) {
        _state.update { current ->
            current.copy(drafts = current.drafts + (sessionKey to draft))
        }
    }

    fun toggleToolGroupExpanded(groupId: String) {
        _state.update { current ->
            val updated = if (groupId in current.expandedToolGroups) {
                current.expandedToolGroups - groupId
            } else {
                current.expandedToolGroups + groupId
            }
            current.copy(expandedToolGroups = updated)
        }
    }

    fun markPlanReviewed(interactionId: String) {
        _state.update { it.copy(reviewedPlanIds = it.reviewedPlanIds + interactionId) }
    }

    fun openAgentInSubwindow(sessionKey: SessionKey, tab: SubwindowTab = SubwindowTab.Terminal) {
        _state.update {
            it.copy(
                selectedAgentSessionKey = sessionKey,
                subwindowMode = SubwindowMode.AgentInspector(sessionKey, tab),
            )
        }
        loadSessionItems(sessionKey)
        ensureTerminalPreview(sessionKey)
    }

    fun switchSubwindowTab(tab: SubwindowTab) {
        _state.update { current ->
            val mode = current.subwindowMode as? SubwindowMode.AgentInspector ?: return@update current
            current.copy(subwindowMode = mode.copy(tab = tab))
        }
    }

    fun closeSubwindow() {
        _state.update { it.copy(subwindowMode = SubwindowMode.None) }
    }

    fun openPicoHooksSubwindow() {
        _state.update { it.copy(subwindowMode = SubwindowMode.PicoHooks) }
    }

    /** Matches visionOS Needs You behavior: jumps to oldest pending interaction, or cycles to the next one. */
    fun reviewNextNeedsYou() {
        val pending = _state.value.actionableInteractions
        if (pending.isEmpty()) {
            _state.update { it.copy(subwindowMode = SubwindowMode.NeedsYouReviewer(null)) }
            return
        }
        val currentId = (_state.value.subwindowMode as? SubwindowMode.NeedsYouReviewer)?.interactionId
        val currentIdx = pending.indexOfFirst { it.id == currentId }
        val next = if (currentIdx >= 0 && pending.size > 1) {
            pending[(currentIdx + 1) % pending.size]
        } else {
            pending.first()
        }
        _state.update {
            it.copy(
                selectedAgentSessionKey = next.sessionKey,
                subwindowMode = SubwindowMode.NeedsYouReviewer(next.id),
            )
        }
        loadSessionItems(next.sessionKey)
    }

    fun popOutAgentWindow(context: Context, sessionKey: SessionKey) {
        _state.update {
            it.copy(
                selectedAgentSessionKey = sessionKey,
                poppedAgentWindowKey = sessionKey,
            )
        }
        loadSessionItems(sessionKey)
        ensureTerminalPreview(sessionKey)
        PicoOsHooks.openDetachedAgentWindow(context, sessionKey.machineId, sessionKey.sessionId)
    }

    fun openRemoteScreenWindow(context: Context, machine: Machine) {
        val isDemo = _state.value.workspaceMode == WorkspaceMode.Demo
        val existing = _state.value.remoteScreenTargets[machine.id]
        val target = RemoteScreenTarget(
            machineId = machine.id,
            machineName = machine.displayName,
            hubUrl = activeHubUrl,
            bearerToken = activeToken,
            hubFingerprint = activeFingerprint,
            demoMode = isDemo,
            viewOnly = existing?.viewOnly ?: true,
            directVncAddress = existing?.directVncAddress.orEmpty(),
        )
        _state.update { current ->
            current.copy(
                remoteScreenTargets = current.remoteScreenTargets + (machine.id to target),
                activeRemoteScreenMachineId = machine.id,
            )
        }
        PicoOsHooks.openDetachedRemoteScreenWindow(context, machine.id)
    }

    fun toggleRemoteScreenViewOnly(machineId: String? = null) {
        _state.update { current ->
            val target = machineId?.let { current.remoteScreenTargets[it] }
                ?: current.remoteScreenTarget
                ?: return@update current
            val updated = target.copy(viewOnly = !target.viewOnly)
            current.copy(remoteScreenTargets = current.remoteScreenTargets + (target.machineId to updated))
        }
    }

    fun updateDirectVncAddress(address: String, machineId: String? = null) {
        _state.update { current ->
            val target = machineId?.let { current.remoteScreenTargets[it] }
                ?: current.remoteScreenTarget
                ?: return@update current
            val updated = target.copy(directVncAddress = address)
            current.copy(remoteScreenTargets = current.remoteScreenTargets + (target.machineId to updated))
        }
    }

    fun toggleVoiceListening() {
        _state.update { it.copy(voiceListening = !it.voiceListening) }
    }

    fun dispatchVoicePrompt(prompt: String) {
        val target = _state.value.activeAssistantSession?.key ?: return
        _state.update { it.copy(voiceListening = false, primaryDestination = PrimaryDestination.Assistant) }
        sendMessage(target, prompt)
    }

    fun enterDemo(context: Context) {
        teardownActiveHub()
        val localizedContext = SpatialLocale.wrapContext(context)
        scope.launch {
            val demo = DemoHub.fromAssets(localizedContext, scope)
            activeDemoHub = demo
            activeChatTransport = demo
            activeMessageTransport = demo
            activeHubScope = demo.hubScope
            activeHubUrl = null
            activeToken = null

            val assistantInfo = runCatching { demo.assistant() }.getOrNull()
            val mainId = (assistantInfo?.get("main") as? JsonPrimitive)?.contentOrNull
            val machines = runCatching { demo.machines() }.getOrDefault(emptyList())
            val sessions = runCatching { demo.sessions() }.getOrDefault(emptyList())
            val interactions = runCatching { demo.interactions() }.getOrDefault(emptyList())
            val initialAssistant = sessions.firstOrNull { it.assistant && it.sessionId == mainId }
                ?: sessions.firstOrNull { it.assistant }
            val initialAgent = sessions.firstOrNull { !it.assistant }
            val initialScreen = machines.firstOrNull()?.let { m ->
                RemoteScreenTarget(
                    machineId = m.id,
                    machineName = m.displayName,
                    demoMode = true,
                    viewOnly = true,
                )
            }

            _state.update { current ->
                SpatialUiState(
                    workspaceMode = WorkspaceMode.Demo,
                    primaryDestination = current.primaryDestination,
                    selectedLanguageTag = current.selectedLanguageTag,
                    machines = machines,
                    sessions = sessions,
                    mainAssistantSessionId = mainId,
                    selectedAssistantSessionKey = initialAssistant?.key,
                    selectedAgentSessionKey = initialAgent?.key,
                    pendingInteractions = interactions,
                    remoteScreenTargets = initialScreen?.let { mapOf(it.machineId to it) }.orEmpty(),
                    activeRemoteScreenMachineId = initialScreen?.machineId,
                )
            }

            initialAssistant?.key?.let(::loadSessionItems)
            initialAgent?.key?.let { key ->
                loadSessionItems(key)
                ensureTerminalPreview(key)
            }

            attachHubCollectors(demo)
            noticeCollectorJob = scope.launch {
                demo.notices.collect { note ->
                    _state.update { it.copy(bannerNotice = note) }
                }
            }
            demo.reconnect()
        }
    }

    fun exitDemo() {
        teardownActiveHub()
        _state.update {
            SpatialUiState(
                selectedLanguageTag = it.selectedLanguageTag,
                workspaceMode = WorkspaceMode.Unpaired,
            )
        }
    }

    fun onQrPairingScanned(context: Context, scannedText: String, confirmedReplace: Boolean = false) {
        if (!confirmedReplace && _state.value.workspaceMode is WorkspaceMode.Live) {
            _state.update {
                it.copy(
                    pairingLinkInput = scannedText,
                    pendingPairLinkConfirmation = scannedText,
                    settingsOpen = true,
                    settingsSection = SettingsSection.Connection,
                    pairingStatus = PairingStatus.Idle,
                )
            }
            return
        }
        _state.update { it.copy(pairingLinkInput = scannedText, pendingPairLinkConfirmation = null) }
        pairFromInputs(context, scannedText, "")
    }

    fun confirmPendingPairLink(context: Context) {
        val link = _state.value.pendingPairLinkConfirmation ?: return
        onQrPairingScanned(context, link, confirmedReplace = true)
    }

    fun dismissPendingPairLink() {
        _state.update { it.copy(pendingPairLinkConfirmation = null) }
    }

    fun pairFromInputs(context: Context, rawLink: String = _state.value.pairingLinkInput, manualToken: String = _state.value.pairingTokenInput) {
        val parsed = PairingInputParser.parse(rawLink, manualToken)
        if (parsed == null) {
            _state.update { it.copy(pairingStatus = PairingStatus.Failed("invalid_input")) }
            return
        }
        scope.launch {
            _state.update {
                it.copy(
                    pairingStatus = PairingStatus.Connecting("probe"),
                    pendingPairLinkConfirmation = null,
                )
            }
            val addresses = listOf(parsed.url) + parsed.alternates
            var client: HubPairingClient? = null
            try {
                client = HubPairingClient(
                    expectedHubId = parsed.hubId,
                    fingerprint = parsed.fingerprint,
                    addresses = addresses,
                    version = BuildConfig.VERSION_NAME,
                )
                val paired = client.pair(
                    token = parsed.token,
                    deviceName = "PICO Space Pro",
                ) { progress ->
                    _state.update { it.copy(pairingStatus = PairingStatus.Connecting(progress.stage.name)) }
                }
                persistPairedHub(context, paired.hubId, paired.address, paired.token, paired.fingerprint, paired.deviceId)
                connectLiveHub(
                    hubId = paired.hubId,
                    address = paired.address,
                    token = paired.token,
                    fingerprint = paired.fingerprint,
                    deviceId = paired.deviceId,
                )
            } catch (error: Exception) {
                _state.update {
                    it.copy(pairingStatus = PairingStatus.Failed(error.message ?: error.javaClass.simpleName))
                }
            } finally {
                client?.close()
            }
        }
    }

    fun disconnectHub(context: Context) {
        clearPersistedHub(context)
        teardownActiveHub()
        _state.update {
            SpatialUiState(
                selectedLanguageTag = it.selectedLanguageTag,
                workspaceMode = WorkspaceMode.Unpaired,
            )
        }
    }

    fun sendMessage(sessionKey: SessionKey, rawText: String) {
        val text = rawText.trim()
        val transport = activeMessageTransport ?: return
        val hubScope = activeHubScope ?: return
        if (text.isEmpty()) return

        val clientMsgId = UUID.randomUUID().toString()
        val optimistic = OptimisticMessage(
            clientMessageId = clientMsgId,
            text = text,
            status = OptimisticStatus.Processing,
        )
        // Super Rule 5: immediate local feedback ("Processing") before network scheduling or model output.
        _state.update { current ->
            val prevList = current.optimisticMessages[sessionKey].orEmpty()
            current.copy(
                drafts = current.drafts + (sessionKey to ""),
                optimisticMessages = current.optimisticMessages + (sessionKey to (prevList + optimistic)),
            )
        }

        scope.launch {
            val result = runCatching {
                transport.send(
                    MessageRequest(
                        scope = hubScope,
                        session = sessionKey,
                        text = text,
                        clientMessageId = clientMsgId,
                    ),
                )
            }.getOrElse { err ->
                MessageTransportResult.HubError(error = err.message, retryable = true)
            }
            when (result) {
                MessageTransportResult.Accepted, MessageTransportResult.Kept, MessageTransportResult.Held -> {
                    _state.update { current ->
                        val updated = current.optimisticMessages[sessionKey].orEmpty().map {
                            if (it.clientMessageId == clientMsgId) it.copy(status = OptimisticStatus.Delivered) else it
                        }
                        current.copy(optimisticMessages = current.optimisticMessages + (sessionKey to updated))
                    }
                    loadSessionItems(sessionKey)
                }
                else -> {
                    val reason = (result as? MessageTransportResult.HubError)?.error
                    _state.update { current ->
                        val updated = current.optimisticMessages[sessionKey].orEmpty().map {
                            if (it.clientMessageId == clientMsgId) {
                                it.copy(status = OptimisticStatus.Failed, error = reason)
                            } else it
                        }
                        val restoredDraft = current.drafts[sessionKey].orEmpty().ifEmpty { text }
                        current.copy(
                            drafts = current.drafts + (sessionKey to restoredDraft),
                            optimisticMessages = current.optimisticMessages + (sessionKey to updated),
                        )
                    }
                }
            }
        }
    }

    fun resolveInteraction(
        interaction: Interaction,
        action: AnswerAction,
        draft: AnswerDraft = AnswerDraft(),
    ) {
        val transport = activeChatTransport ?: return
        val context = AnswerContext(
            fullPlanRead = interaction.id in _state.value.reviewedPlanIds || interaction.kind != "plan",
        )
        val built = AnswerBuilder.build(interaction, action, draft, context)
        val resolution = built.resolution ?: return
        scope.launch {
            runCatching {
                transport.resolveOccurrence(interaction, resolution)
            }.onSuccess {
                _state.update { current ->
                    val remaining = current.pendingInteractions.filterNot { it.id == interaction.id }
                    val nextSubwindow = when (val mode = current.subwindowMode) {
                        is SubwindowMode.NeedsYouReviewer -> {
                            val nextId = remaining.firstOrNull { !it.isDisplayMirror && !it.isSupervisorHeld }?.id
                            SubwindowMode.NeedsYouReviewer(nextId)
                        }
                        else -> mode
                    }
                    current.copy(
                        pendingInteractions = remaining,
                        subwindowMode = nextSubwindow,
                    )
                }
                loadSessionItems(interaction.sessionKey)
            }.onFailure { err ->
                _state.update { it.copy(bannerNotice = err.message ?: err.javaClass.simpleName) }
            }
        }
    }

    fun sendTerminalKeys(sessionKey: SessionKey, keys: List<String>, text: String = "") {
        val liveTerminal = activeTerminalTransport
        if (liveTerminal != null) {
            scope.launch {
                val failed = runCatching { liveTerminal.keys(sessionKey, keys, text) }.exceptionOrNull()
                if (failed != null) {
                    _state.update { it.copy(bannerNotice = failed.message ?: failed.javaClass.simpleName) }
                }
            }
            return
        }
        // Interactive local VT grid update in Demo Mode so spatial terminal keys feel immediate.
        val rendered = buildString {
            if (text.isNotEmpty()) append("\r\n$ ").append(text)
            if ("Enter" in keys || text.endsWith("\n")) append("\r\n[demo] command queued on workstation\r\n$ ")
            if ("C-c" in keys) append("^C\r\n$ ")
        }
        if (rendered.isNotEmpty()) {
            val snapshot = synchronized(terminalGridsLock) {
                val grid = terminalGrids.getOrPut(sessionKey) { createDemoTerminalGrid(sessionKey) }
                grid.apply(full = false, cols = 88, rows = 26, bytes = rendered.toByteArray(), keep = true)
                buildTerminalSnapshotLocked(grid, isLive = false)
            }
            publishTerminalSnapshot(sessionKey, snapshot)
        }
    }

    fun handleIncomingCommand(context: Context, command: PicoOsHooks.ResolvedIntentCommand) {
        when (command) {
            PicoOsHooks.ResolvedIntentCommand.OpenAssistant -> selectPrimaryDestination(PrimaryDestination.Assistant)
            PicoOsHooks.ResolvedIntentCommand.OpenAgents -> selectPrimaryDestination(PrimaryDestination.Agents)
            PicoOsHooks.ResolvedIntentCommand.ReviewNeedsYou -> reviewNextNeedsYou()
            PicoOsHooks.ResolvedIntentCommand.StartQrPairing -> QrPairingScanActivity.launch(context)
            PicoOsHooks.ResolvedIntentCommand.EnterDemo -> enterDemo(context)
            is PicoOsHooks.ResolvedIntentCommand.PairLink -> onQrPairingScanned(context, command.link)
            is PicoOsHooks.ResolvedIntentCommand.OpenAgentWindow -> {
                val target = if (!command.machineId.isNullOrBlank() && !command.sessionId.isNullOrBlank()) {
                    SessionKey(command.machineId, command.sessionId)
                } else {
                    _state.value.agentSessions.firstOrNull()?.key
                }
                if (target != null) popOutAgentWindow(context, target)
            }
            is PicoOsHooks.ResolvedIntentCommand.OpenRemoteScreen -> {
                val machine = command.machineId?.let { id -> _state.value.machines.firstOrNull { it.id == id } }
                    ?: _state.value.machines.firstOrNull { it.online }
                    ?: _state.value.machines.firstOrNull()
                if (machine != null) openRemoteScreenWindow(context, machine)
            }
        }
    }

    fun loadSessionItems(sessionKey: SessionKey) {
        val transport = activeChatTransport ?: return
        scope.launch {
            runCatching {
                transport.items(sessionKey, ItemsQuery())
            }.onSuccess { response ->
                _state.update { current ->
                    current.copy(itemsBySession = current.itemsBySession + (sessionKey to response.items))
                }
            }
        }
    }

    private fun ensureTerminalPreview(sessionKey: SessionKey) {
        val liveTerminal = activeTerminalTransport
        if (liveTerminal != null) {
            scope.launch {
                runCatching { liveTerminal.screen(sessionKey) }.onSuccess { screen ->
                    val snapshot = synchronized(terminalGridsLock) {
                        val grid = terminalGrids.getOrPut(sessionKey) { ScrollbackGrid() }
                        grid.apply(
                            full = true,
                            cols = 88,
                            rows = 26,
                            bytes = screen.text.toByteArray(),
                            keep = false,
                        )
                        buildTerminalSnapshotLocked(grid, isLive = true)
                    }
                    publishTerminalSnapshot(sessionKey, snapshot)
                }
                val subscribed = liveTerminal.subscribe(
                    key = sessionKey,
                    epoch = null,
                    after = 0,
                    size = TerminalSize(cols = 88, rows = 26),
                    takeover = false,
                )
                if (!subscribed && sessionKey !in _state.value.terminalSnapshots) {
                    val snapshot = synchronized(terminalGridsLock) {
                        val grid = terminalGrids.getOrPut(sessionKey) { createDemoTerminalGrid(sessionKey) }
                        buildTerminalSnapshotLocked(grid, isLive = false)
                    }
                    publishTerminalSnapshot(sessionKey, snapshot)
                }
            }
            return
        }
        val snapshot = synchronized(terminalGridsLock) {
            val grid = terminalGrids.getOrPut(sessionKey) { createDemoTerminalGrid(sessionKey) }
            buildTerminalSnapshotLocked(grid, isLive = false)
        }
        publishTerminalSnapshot(sessionKey, snapshot)
    }

    private fun createDemoTerminalGrid(sessionKey: SessionKey): ScrollbackGrid {
        val session = _state.value.sessions.firstOrNull { it.key == sessionKey }
        val title = session?.displayTitle ?: sessionKey.sessionId
        val machine = _state.value.machines.firstOrNull { it.id == sessionKey.machineId }?.displayName
            ?: sessionKey.machineId
        val sample = buildString {
            append("persona-node · ").append(machine).append(" · ").append(title).append("\r\n")
            append("------------------------------------------------------------\r\n")
            append("$ git status -sb\r\n")
            append("## main...origin/main\r\n")
            append("$ ./gradlew :spacepro:testDebugUnitTest\r\n")
            append("BUILD SUCCESSFUL in 4s\r\n")
            append("agent> Waiting for approval in Spatial Subwindow...\r\n")
            append("$ ")
        }
        return ScrollbackGrid().apply {
            apply(full = true, cols = 88, rows = 26, bytes = sample.toByteArray(), keep = false)
        }
    }

    internal fun applyTerminalEvent(event: TerminalEvent) {
        val key = SessionKey(event.machineId, event.sessionId)
        if (event.streamEnded) {
            _state.update { current ->
                val prev = current.terminalSnapshots[key]
                val updated = if (prev != null) {
                    current.terminalSnapshots + (key to prev.copy(isLive = false))
                } else {
                    current.terminalSnapshots
                }
                current.copy(
                    terminalSnapshots = updated,
                    bannerNotice = event.error?.takeIf(String::isNotBlank) ?: current.bannerNotice,
                )
            }
            return
        }
        val bytes = event.frameBytes ?: return
        val snapshot = synchronized(terminalGridsLock) {
            val grid = terminalGrids.getOrPut(key) { ScrollbackGrid() }
            val cols = if (event.cols > 0) event.cols else grid.cols.coerceAtLeast(88)
            val rows = if (event.rows > 0) event.rows else grid.rows.coerceAtLeast(26)
            grid.apply(
                full = event.full,
                cols = cols,
                rows = rows,
                bytes = bytes,
                keep = !event.full,
            )
            buildTerminalSnapshotLocked(grid, isLive = true)
        }
        publishTerminalSnapshot(key, snapshot)
    }

    private fun buildTerminalSnapshotLocked(grid: ScrollbackGrid, isLive: Boolean): TerminalSnapshot {
        val shown = TerminalText.shownRows(grid.screen, grid.cursor?.row)
        val plain = TerminalText.readable(TerminalText.plain(grid.screen.take(shown)))
        return TerminalSnapshot(
            cols = grid.cols,
            rows = grid.rows,
            lines = plain.lines(),
            isLive = isLive,
        )
    }

    private fun publishTerminalSnapshot(sessionKey: SessionKey, snapshot: TerminalSnapshot) {
        _state.update { current ->
            current.copy(terminalSnapshots = current.terminalSnapshots + (sessionKey to snapshot))
        }
    }

    private fun connectLiveHub(
        hubId: String,
        address: String,
        token: String,
        fingerprint: String?,
        deviceId: String?,
    ) {
        teardownActiveHub()
        val hubScope = HubScope(hubId, UUID.randomUUID().toString())
        val config = HubConnectionConfig(
            hubId = hubId,
            fingerprint = fingerprint,
            token = token,
            endpoints = listOf(Endpoint(address, "manual")),
            version = BuildConfig.VERSION_NAME,
            deviceId = deviceId,
        )
        val connection = OkHttpHubConnection(
            config = config,
            initialNetwork = HubNetwork(id = "spacepro", available = true),
            onReady = { conn ->
                refreshLiveSnapshot(conn)
            },
        )
        val chatTransport = HubChatTransport(connection)
        val messageTransport = HttpMessageTransport(hubScope, connection, scope)
        val terminalTransport = HubTerminalTransport(connection)

        activeLiveConnection = connection
        activeChatTransport = chatTransport
        activeMessageTransport = messageTransport
        activeTerminalTransport = terminalTransport
        activeHubScope = hubScope
        activeHubUrl = address
        activeToken = token
        activeFingerprint = fingerprint

        _state.update { current ->
            SpatialUiState(
                workspaceMode = WorkspaceMode.Live(address, hubId, ConnectionState.Connecting),
                primaryDestination = current.primaryDestination,
                selectedLanguageTag = current.selectedLanguageTag,
            )
        }

        attachHubCollectors(connection)
        connectionStateJob?.cancel()
        connectionStateJob = scope.launch {
            connection.state.collect { connState ->
                _state.update { current ->
                    val mode = current.workspaceMode as? WorkspaceMode.Live ?: return@update current
                    current.copy(workspaceMode = mode.copy(connectionState = connState))
                }
            }
        }
    }

    private suspend fun refreshLiveSnapshot(connection: OkHttpHubConnection) {
        val transport = activeChatTransport ?: return
        val machines = runCatching { transport.machines() }.getOrDefault(emptyList())
        val sessions = runCatching { transport.sessions() }.getOrDefault(emptyList())
        val interactions = runCatching { transport.interactions() }.getOrDefault(emptyList())
        (activeMessageTransport as? HttpMessageTransport)?.onReady()
        val initialAssistant = sessions.firstOrNull { it.assistant }
        _state.update { current ->
            current.copy(
                machines = machines,
                sessions = sessions,
                selectedAssistantSessionKey = current.selectedAssistantSessionKey ?: initialAssistant?.key,
                pendingInteractions = interactions,
            )
        }
        initialAssistant?.key?.let { key ->
            loadSessionItems(key)
            val subscribeMsg = buildJsonObject {
                put("type", "subscribe")
                put("machine_id", key.machineId)
                put("session_id", key.sessionId)
            }
            connection.send(subscribeMsg)
        }
    }

    private fun attachHubCollectors(connection: HubConnection) {
        eventCollectorJob?.cancel()
        eventCollectorJob = scope.launch {
            connection.events.collect { event ->
                when (event) {
                    is MachinesEvent -> _state.update { it.copy(machines = event.machines) }
                    is SessionsEvent -> _state.update { current ->
                        val others = current.sessions.filterNot { it.machineId == event.machineId }
                        current.copy(sessions = others + event.sessions)
                    }
                    is ItemsEvent -> _state.update { current ->
                        val key = SessionKey(event.machineId, event.sessionId)
                        val existing = current.itemsBySession[key].orEmpty()
                        val merged = (existing + event.items)
                            .associateBy { it.id }
                            .values
                            .sortedBy { it.seq }
                        current.copy(itemsBySession = current.itemsBySession + (key to merged))
                    }
                    is InteractionEvent -> _state.update { current ->
                        val others = current.pendingInteractions.filterNot { it.id == event.interaction.id }
                        current.copy(pendingInteractions = others + event.interaction)
                    }
                    is InteractionResolvedEvent -> _state.update { current ->
                        current.copy(pendingInteractions = current.pendingInteractions.filterNot { it.id == event.id })
                    }
                    is TerminalEvent -> applyTerminalEvent(event)
                    else -> Unit
                }
            }
        }
    }

    private fun teardownActiveHub() {
        eventCollectorJob?.cancel()
        noticeCollectorJob?.cancel()
        connectionStateJob?.cancel()
        eventCollectorJob = null
        noticeCollectorJob = null
        connectionStateJob = null
        activeDemoHub?.close()
        activeDemoHub = null
        activeLiveConnection?.close()
        activeLiveConnection = null
        activeChatTransport = null
        activeMessageTransport = null
        activeTerminalTransport = null
        activeHubScope = null
        activeHubUrl = null
        activeToken = null
        activeFingerprint = null
        synchronized(terminalGridsLock) {
            terminalGrids.clear()
        }
    }

    private fun persistPairedHub(
        context: Context,
        hubId: String,
        address: String,
        token: String,
        fingerprint: String?,
        deviceId: String?,
    ) {
        SecureHubStore.save(
            context,
            SecureHubStore.StoredHub(
                hubId = hubId,
                address = address,
                token = token,
                fingerprint = fingerprint,
                deviceId = deviceId,
            ),
        )
    }

    private fun clearPersistedHub(context: Context) {
        SecureHubStore.clear(context)
    }

    private fun restoreSavedHubIfPresent(context: Context) {
        val stored = SecureHubStore.load(context) ?: return
        connectLiveHub(stored.hubId, stored.address, stored.token, stored.fingerprint, stored.deviceId)
    }

    companion object {
        val shared: SpatialAppController = SpatialAppController()
    }
}
