# InstaFirstMessage v0.2
Experimental standalone arm64 iOS 15+ dynamic library. Hook scoped to IGDirectThreadViewController (class name confirmed in Sparkle). No guessed private API, no external server, no message storage. Uses existing message list scrolling/pagination, with cancellation and timeout; oldest loaded message is not proof of reaching the first message. Inject into a decrypted Instagram IPA and re-sign. Device testing required. The dedicated workflow compiles using Xcode and publishes an experimental release only after build succeeds. The Theos Makefile is an alternative.

V0.2 uses animated approach, waits for visible native loading up to 150 seconds, retries the edge when idle, and does not claim the first message is verified. Long press the arrow to inspect/copy a technical report with class names and selector names, no message contents. Remove v0.1 before injecting v0.2.

V0.3 jumps to each new oldest loaded edge immediately, even when a spinner is visible. It cannot bypass server-side pagination. Long press to copy expanded class and selector diagnostics. Remove earlier dylib before injecting.
