# visionOS App

原生 visionOS 版 Persona（`apple/` 里的 `PersonaVision` target，#1687）：和 iOS App 同一套逻辑层（`Shared/`、`Persona/App`）和内容视图，
外面是 visionOS 自己的壳（`apple/Vision/`）。做法照 Mac 版（`docs/mac.md`「做法」），不为 visionOS 改 iOS 和 Mac 的样子。

## 做法

- 编译的源码：`Vision/` + `Shared/` + `Persona/`（去掉 iOS 的 Info.plist 和 entitlements），再加实时活动里 AppModel 要读的形象图
  （`LiveActivity/FleetPersona.swift`、`FleetIslandViews.swift`）。Bundle id 和 iOS 版相同，`TARGETED_DEVICE_FAMILY` 为 7。
- iOS 专用的分支：visionOS 上有同样 API 的（UIKit 视图、WebKit、AVFoundation、PhotosUI…）把 `#if os(iOS)` 扩成 `#if os(iOS) || os(visionOS)`，
  直接用 iOS 的代码。新代码写 `#if os(iOS)` 时要想一下 visionOS 能不能也走这一支，不能就给 visionOS 一个同名替身，别让 PersonaVision 编不过。
- visionOS 标成不可用的 SwiftUI 修饰符（`scrollDismissesKeyboard`、`navigationSubtitle`、`scrollEdgeEffectHidden`、`GlassEffectContainer`、
  `sharedBackgroundVisibility`）在 `Vision/Compat/SwiftUICompat.swift` 里给同名的 visionOS 版本，页面照常写。
- `UIGestureRecognizerRepresentable` 只有 iOS 有：消息的长按手势在 `Vision/Media/MessageGestures.swift` 用 SwiftUI 手势重写同名类型（注视加长捏合）。

## 和 iOS 的对应

| iOS | visionOS |
| --- | --- |
| 实时活动、灵动岛、灵动岛设置 | 没有。`LiveActivityController` 换成只保存 hub 推来的状态的替身（`Vision/App/VisionStandIns.swift`），给「需要你」装饰条用；设置里不显示灵动岛 |
| 拍照、扫码配对 | Vision Pro 不把摄像头给 App：`CameraPicker.isAvailable` 为 false，菜单里不出「拍照」；配对用粘贴链接 |
| 触感反馈 | 空操作 |
| 抽屉、侧滑切换 | 捏合拖动在 visionOS 上是滚动：远程画面的抽屉不能下拉关闭（点把手关），对话的左右分页只用按钮切 |
| VNC 画中画 | 没有（visionOS 不支持 sample buffer 画中画）：`VNCPiP.supported` 为 false，只开完整页 |
| 液态玻璃 | 窗口本身就是玻璃：玻璃容器只做布局，表面用系统材质 |

## 壳

- 主窗口的 tab 用系统 `TabView`，visionOS 画成窗口左侧竖排的装饰条；选中状态和 iOS 是同一个来源（`docs/shell.md`）。
- 对话可以单独开一个窗口（`WindowGroup(for: SessionKey.self)`），系统会恢复这些窗口。
- 主窗口底部的「需要你」装饰条：有等你回答的提问、计划、工具授权时显示个数，点了去处理；没有就不显示。

## 构建、运行、截图

```bash
eval "$(python3 scripts/persona_config.py env)"
python3 scripts/persona_config.py xcconfig
(cd apple && xcodegen generate)
xcodebuild -project apple/Persona.xcodeproj -scheme PersonaVision \
  -destination 'generic/platform=visionOS Simulator' -derivedDataPath build/DD-vision \
  CODE_SIGN_IDENTITY=- CODE_SIGNING_ALLOWED=YES DEVELOPMENT_TEAM= build
xcrun simctl install <udid> build/DD-vision/Build/Products/Debug-xrsimulator/Persona.app
xcrun simctl launch <udid> <bundle id> -openWelcome YES -demo.on YES   # 体验模式的演示数据
xcrun simctl io <udid> screenshot vision.png
```

- 模拟器上要用本机自签名（`CODE_SIGN_IDENTITY=-`）：`CODE_SIGNING_ALLOWED=NO` 编出来的读写不了钥匙串，进不了体验模式。
- 改了 iOS / Mac 共用的代码，三个都编一遍：`Persona`、`PersonaMac`、`PersonaVision`。
- visionOS 模拟器上 `simctl terminate` 之后再 `launch`，常常不出窗口（进程在、场景没建）：先 `simctl shutdown` 再 `boot`。
