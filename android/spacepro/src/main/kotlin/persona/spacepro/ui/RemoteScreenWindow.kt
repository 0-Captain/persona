package persona.spacepro.ui

import android.annotation.SuppressLint
import android.net.http.SslError
import android.webkit.SslErrorHandler
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import com.pico.spatial.ui.design.Button
import com.pico.spatial.ui.design.ButtonDefaults
import com.pico.spatial.ui.design.PicoTheme
import com.pico.spatial.ui.design.Text
import com.pico.spatial.ui.design.TextField
import com.pico.spatial.ui.design.TitleBar
import persona.spacepro.R
import persona.spacepro.remote.RfbProtocol
import persona.spacepro.state.RemoteScreenTarget
import persona.spacepro.state.SpatialAppController

/**
 * Independent floating spatial Remote Screen / VNC WindowContainer (`persona_remote_screen_window`).
 * Surpasses visionOS (which blocks sample-buffer PiP) by rendering live hub-relayed `/screen/<machine>`
 * streams or direct LAN VNC targets in a dedicated Shared Space floating display.
 */
@Composable
fun RemoteScreenWindow(
    controller: SpatialAppController,
    boundMachineId: String? = null,
    modifier: Modifier = Modifier,
) {
    val state by controller.state.collectAsState()
    val target = boundMachineId?.let { state.remoteScreenTargets[it] } ?: state.remoteScreenTarget
    var reloadNonce by remember { mutableIntStateOf(0) }

    Column(
        modifier = modifier.fillMaxSize(),
        verticalArrangement = Arrangement.spacedBy(SpatialTokens.GapMin),
    ) {
        TitleBar(
            title = {
                Text(
                    text = if (target != null) {
                        stringResource(R.string.spacepro_remote_screen_title, target.machineName)
                    } else {
                        stringResource(R.string.spacepro_open_remote_screen)
                    },
                    style = spatialTitleStyle(),
                    maxLines = 1,
                )
            },
            trailingActions = {
                if (target != null) {
                    Row(horizontalArrangement = Arrangement.spacedBy(SpatialTokens.GapMin)) {
                        Button(
                            onClick = { controller.toggleRemoteScreenViewOnly(target.machineId) },
                            size = ButtonDefaults.Regular,
                            modifier = Modifier.spatialHitTarget(),
                            colors = ButtonDefaults.buttonColors(
                                containerColor = if (target.viewOnly) PicoTheme.colorScheme.fillSecondary else PicoTheme.colorScheme.fillPrimary,
                                contentColor = if (target.viewOnly) PicoTheme.colorScheme.labelPrimary else PicoTheme.colorScheme.labelPrimaryLight,
                            ),
                        ) {
                            Text(
                                text = stringResource(
                                    if (target.viewOnly) R.string.spacepro_remote_screen_view_only
                                    else R.string.spacepro_remote_screen_control,
                                ),
                                style = spatialBodyStyle(),
                                maxLines = 1,
                            )
                        }
                        Button(
                            onClick = { reloadNonce++ },
                            size = ButtonDefaults.Regular,
                            modifier = Modifier.spatialHitTarget(),
                        ) {
                            Text(text = stringResource(R.string.spacepro_remote_screen_reconnect), style = spatialBodyStyle(), maxLines = 1)
                        }
                    }
                }
            },
        )

        if (target == null) {
            Box(modifier = Modifier.weight(1f).fillMaxWidth().padding(32.dp), contentAlignment = Alignment.Center) {
                Text(
                    text = stringResource(R.string.spacepro_remote_screen_empty),
                    style = spatialBodyStyle(),
                    color = PicoTheme.colorScheme.labelSecondary,
                )
            }
            return
        }

        Box(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .padding(start = 24.dp, end = 24.dp, bottom = 24.dp),
        ) {
            val hubUrl = target.hubUrl
            val bearer = target.bearerToken
            if (!target.demoMode && !hubUrl.isNullOrBlank() && !bearer.isNullOrBlank()) {
                val streamUrl = remember(hubUrl, target.machineId, target.machineName, bearer) {
                    RfbProtocol.buildHubScreenUrl(
                        hubBaseUrl = hubUrl,
                        machineId = target.machineId,
                        machineName = target.machineName,
                        token = bearer,
                    )
                }
                HubRemoteScreenWebView(
                    streamUrl = streamUrl,
                    viewOnly = target.viewOnly,
                    hubFingerprint = target.hubFingerprint,
                    reloadNonce = reloadNonce,
                    modifier = Modifier.fillMaxSize(),
                )
            } else {
                DemoRemoteScreenCanvas(
                    target = target,
                    onUpdateDirectVnc = { addr -> controller.updateDirectVncAddress(addr, target.machineId) },
                    onConnectDirectVnc = { reloadNonce++ },
                )
            }
        }
    }
}

@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun HubRemoteScreenWebView(
    streamUrl: String,
    viewOnly: Boolean,
    hubFingerprint: String?,
    reloadNonce: Int,
    modifier: Modifier = Modifier,
) {
    val loadKey = "$streamUrl::$reloadNonce"
    AndroidView(
        modifier = modifier.clip(RoundedCornerShape(SpatialTokens.CardRadius)),
        factory = { context ->
            WebView(context).apply {
                settings.javaScriptEnabled = true
                settings.domStorageEnabled = true
                settings.mediaPlaybackRequiresUserGesture = false
                webViewClient = createPinnedHubWebViewClient(hubFingerprint = hubFingerprint, initialViewOnly = viewOnly)
                tag = loadKey
                loadUrl(streamUrl)
            }
        },
        update = { webView ->
            webView.webViewClient = createPinnedHubWebViewClient(hubFingerprint = hubFingerprint, initialViewOnly = viewOnly)
            if (webView.tag != loadKey) {
                webView.tag = loadKey
                webView.loadUrl(streamUrl)
            } else {
                webView.evaluateJavascript(
                    "window.personaScreen && window.personaScreen.setControl(${!viewOnly});",
                    null,
                )
            }
        },
    )
}

private fun createPinnedHubWebViewClient(
    hubFingerprint: String?,
    initialViewOnly: Boolean,
): WebViewClient = object : WebViewClient() {
    override fun onPageFinished(view: WebView, url: String?) {
        super.onPageFinished(view, url)
        view.evaluateJavascript(
            "window.personaScreen && window.personaScreen.setControl(${!initialViewOnly});",
            null,
        )
    }

    override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
        val cert = error.certificate?.x509Certificate
        val pinned = cert != null && RfbProtocol.matchesSpkiFingerprint(cert.publicKey.encoded, hubFingerprint)
        if (pinned) {
            handler.proceed()
        } else {
            handler.cancel()
        }
    }
}

@Composable
private fun DemoRemoteScreenCanvas(
    target: RemoteScreenTarget,
    onUpdateDirectVnc: (String) -> Unit,
    onConnectDirectVnc: () -> Unit,
) {
    val parsedVnc = remember(target.directVncAddress) { RfbProtocol.parseVncAddress(target.directVncAddress) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .clip(RoundedCornerShape(SpatialTokens.WindowRadius))
            .background(SpatialAccents.TerminalSurface)
            .padding(SpatialTokens.CardInset),
        verticalArrangement = Arrangement.spacedBy(SpatialTokens.GapMin),
    ) {
        // Concentric inner viewport: WindowRadius (28dp) - CardInset (12dp) = CardRadius (16dp).
        Column(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .clip(RoundedCornerShape(SpatialTokens.CardRadius))
                .background(SpatialAccents.NeutralSurface)
                .padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                text = target.machineName,
                style = spatialSubtitleStyle(),
                color = SpatialAccents.TerminalPrompt,
            )
            Text(
                text = stringResource(R.string.spacepro_remote_screen_demo_note),
                style = spatialBodyStyle(),
                color = SpatialAccents.TerminalText,
            )
            Text(
                text = RfbProtocol.CLIENT_VERSION_3_8.trim(),
                style = spatialMetaStyle().copy(fontFamily = FontFamily.Monospace),
                color = SpatialAccents.WorkingGreen,
            )
            if (parsedVnc != null) {
                Text(
                    text = "${parsedVnc.host}:${parsedVnc.port}",
                    style = spatialMetaStyle().copy(fontFamily = FontFamily.Monospace),
                    color = SpatialAccents.TerminalText,
                )
            }
        }

        Column(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 4.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Spacer(modifier = Modifier.height(2.dp))
            Text(
                text = stringResource(R.string.spacepro_remote_screen_direct_vnc_label),
                style = spatialMetaStyle(),
                color = PicoTheme.colorScheme.labelSecondary,
            )
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(SpatialTokens.GapMin),
            ) {
                TextField(
                    value = target.directVncAddress,
                    onValueChange = onUpdateDirectVnc,
                    modifier = Modifier.weight(1f).defaultMinSize(minHeight = SpatialTokens.HitMin),
                    singleLine = true,
                )
                Button(
                    onClick = onConnectDirectVnc,
                    enabled = parsedVnc != null,
                    size = ButtonDefaults.Regular,
                    modifier = Modifier.spatialHitTarget(),
                    colors = ButtonDefaults.buttonColors(
                        containerColor = PicoTheme.colorScheme.fillPrimary,
                        contentColor = PicoTheme.colorScheme.labelPrimaryLight,
                    ),
                ) {
                    Text(text = stringResource(R.string.spacepro_remote_screen_connect_vnc), style = spatialBodyStyle(), maxLines = 1)
                }
            }
        }
    }
}
