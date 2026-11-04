package persona.android

import android.Manifest
import android.content.ComponentName
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.core.view.WindowCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.lifecycleScope
import dagger.hilt.android.AndroidEntryPoint
import persona.android.navigation.LaunchAdapter
import persona.android.navigation.LocalDeveloperTools
import persona.android.navigation.notificationRoute
import persona.android.navigation.open
import persona.android.navigation.terminalLink
import persona.android.platform.LockScreenTests
import persona.android.platform.PlatformPairing
import persona.android.platform.PlatformRoot
import persona.android.ui.AppServices
import persona.android.ui.AppearanceOverride
import persona.core.contracts.LarkFeatures
import persona.core.contracts.api.HubConnection
import persona.core.designsystem.GlassThrottle
import persona.core.designsystem.PersonaTheme
import persona.core.designsystem.LocalAppStyleStore
import persona.core.designsystem.LocalGlassLevel
import persona.core.designsystem.LocalPersonaDesign
import persona.core.navigation.*
import persona.feature.settings.SettingsServices
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.launch
import javax.inject.Inject

@AndroidEntryPoint
class MainActivity : ComponentActivity() {
    @Inject lateinit var settingsServices: SettingsServices
    /** The hubs' channels, for the 「来自 微信」 marks on messages and conversations (docs/channels.md「来源标记」). */
    @Inject lateinit var channelDirectory: persona.core.contracts.api.ChannelDirectory
    @Inject lateinit var connection: HubConnection
    @Inject lateinit var shell: AppServices
    @Inject lateinit var platformPairing: PlatformPairing
    @Inject lateinit var translator: persona.feature.inbox.Translator

    /** A destination from a notification, deep link or share; resolved once session metadata allows. */
    private val openNavigation = mutableStateOf<((Router) -> ResolvedRoute?)?>(null)
    /** Only a debug launch adapter overrides the system appearance. */
    private val darkTheme = mutableStateOf<Boolean?>(null)

    private val askNotifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}
    /** Installed only by the debug manifest; release builds have no launch adapter or developer pages. */
    private val launchAdapter: LaunchAdapter? by lazy {
        // A legacy launcher alias does not inherit target metadata; always query the canonical Activity.
        packageManager.getActivityInfo(ComponentName(this, MainActivity::class.java), PackageManager.GET_META_DATA).metaData
            ?.getString("jarvis.launchAdapter")
            ?.let { Class.forName(it).getDeclaredConstructor().newInstance() as LaunchAdapter }
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // A recreated activity already restored its back stacks; replaying the launch intent would navigate again.
        if (savedInstanceState == null) handle(intent)
        else launchAdapter?.read(intent)?.let { input ->
            darkTheme.value = input.darkTheme
            shell.automation = input.automation
            shell.posture.value = input.posture
            input.style?.let { (application as PersonaApp).appearance.setStyle(it) }
        }
        if (Build.VERSION.SDK_INT >= 33 && !shell.automation && !shell.demoSaved()) {
            askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        val app = application as PersonaApp
        lifecycleScope.launch { shell.restoreDemo() }
        persona.android.platform.GlassFrameMonitor.attach(this) { !shell.automation }
        setContent {
            val forced = darkTheme.value
            val style by app.appearance.style.collectAsStateWithLifecycle()
            val glassPreference by app.appearance.glass.collectAsStateWithLifecycle()
            val face by app.appearance.face.collectAsStateWithLifecycle()
            val pack by app.personas.current.collectAsStateWithLifecycle()
            // Levels are ordered best first, so the lower of the two choices is the later one.
            val glassLevel = maxOf(app.appearance.deviceLevel(glassPreference), GlassThrottle.ceiling.value)
            val channels by channelDirectory.channels.collectAsStateWithLifecycle()
            // What the selected hub offers, from its hello: Feishu through the Open Lark plugin (#1530), the main
            // conversation's actions (#1727).
            val features by remember(app) {
                app.hub.flatMapLatest { it?.connection?.serverFeatures ?: flowOf(emptySet()) }.distinctUntilChanged()
            }.collectAsStateWithLifecycle(emptySet())
            val lark = remember(features) { LarkFeatures.of(features) }
            AppearanceOverride(forced) { CompositionLocalProvider(
                LocalDeveloperTools provides launchAdapter?.tools,
                persona.core.designsystem.LocalChannels provides channels,
                persona.core.designsystem.LocalLarkFeatures provides lark,
                persona.core.designsystem.LocalHubFeatures provides features,
                persona.feature.inbox.LocalTranslator provides translator,
                LocalAppStyleStore provides app.appearance,
                LocalGlassLevel provides glassLevel,
                LocalPersonaDesign provides face,
                persona.core.designsystem.LocalPersonaStore provides app.personas,
                persona.core.designsystem.LocalPersonaPack provides pack,
                persona.core.designsystem.LocalPersonaName provides (pack?.manifest?.name ?: "Persona"),
            ) {
                val dark = isSystemInDarkTheme()
                SideEffect {
                    WindowCompat.getInsetsController(window, window.decorView).apply {
                        isAppearanceLightStatusBars = !dark
                        isAppearanceLightNavigationBars = !dark
                    }
                }
                PersonaTheme(darkTheme = dark, style = style) {
                    val hub by app.hub.collectAsStateWithLifecycle()
                    val ready by app.pairingReady.collectAsStateWithLifecycle()
                    val failed by app.pairingRestoreError.collectAsStateWithLifecycle()
                    if (ready) PlatformRoot(hub = hub, openNavigation = openNavigation, services = settingsServices, shell = shell)
                    else Surface(Modifier.fillMaxSize()) {
                        Column(Modifier.fillMaxSize().safeDrawingPadding().padding(24.dp)) {
                            if (failed) {
                                Text("配对信息暂时无法读取，原数据已保留。")
                                TextButton(onClick = app::restorePairing) { Text("重试", maxLines = 1) }
                            } else CircularProgressIndicator()
                        }
                    }
                }
            } }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handle(intent)
    }

    override fun onStart() {
        super.onStart()
        (application as PersonaApp).hub.value?.kick()
    }

    private fun handle(intent: Intent?) {
        if (intent == null) return
        if (intent.getBooleanExtra(LockScreenTests.EXTRA_LOCK_TEST, false)) {
            pendingLockTest.value = true
            intent.removeExtra(LockScreenTests.EXTRA_LOCK_TEST)
        }
        launchAdapter?.read(intent)?.let { input ->
            darkTheme.value = input.darkTheme
            shell.automation = input.automation
            shell.posture.value = input.posture
            input.style?.let { (application as PersonaApp).appearance.setStyle(it) }
            openNavigation.value = focusing(input.resolve)
            input.prepare?.let { prepare -> lifecycleScope.launch {
                try { prepare(shell) }
                catch (cancelled: CancellationException) { throw cancelled }
                catch (error: Exception) { shell.feedback.failure(error) }
            } }
            input.pairing?.let { request ->
                lifecycleScope.launch {
                    try {
                        platformPairing.pair(request)
                        // Automated launches skip the first-run checklist so pages can be captured directly.
                        if (input.automation) platformPairing.completeReadiness()
                    } catch (cancelled: CancellationException) { throw cancelled }
                    catch (error: Exception) { shell.feedback.failure(error) }
                }
            }
            return
        }
        intent.getStringExtra(EXTRA_SESSION)?.let { session ->
            openNavigation.value = { it.parse(RouteInput.Notification(session)) }
        }
        val uri = intent.data ?: return
        if (uri.host == "pair") {
            pendingPairLink.value = uri.toString()
            return
        }
        val link = uri.toString()
        val notification = notificationRoute(uri)
        val terminal = terminalLink(link)
        openNavigation.value = focusing { router ->
            terminal ?: notification?.let { router.open(it) } ?: router.parse(RouteInput.DeepLink(link))
        }
    }

    /** 「问 Persona」 (`focus=composer`): the Persona page focuses its composer once the link is applied. */
    private fun focusing(resolve: (Router) -> ResolvedRoute?): (Router) -> ResolvedRoute? = { router ->
        resolve(router)?.also { if (it.focusComposer) persona.feature.assistant.AssistantComposerFocus.request() }
    }

    companion object {
        val pendingLockTest = mutableStateOf(false)
        const val EXTRA_SESSION = "session"
        /** A pairing link the activity was opened with, for the pairing screen to confirm. */
        val pendingPairLink = mutableStateOf<String?>(null)
    }
}
