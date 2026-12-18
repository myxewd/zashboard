import { bootRuntime, renderBootFailure } from '@/assembly/runtime/boot'

// Boot is intentionally thin: it resolves /manifest.json, the zashd session and the
// remote configuration before any settings-reading module (helper/store/router/App) is
// imported. The real application entry lives in ./app.ts.
const start = async () => {
  let shouldContinue = false

  try {
    const result = await bootRuntime()
    shouldContinue = result.continue
  } catch (error) {
    renderBootFailure(error)
    return
  }

  if (!shouldContinue) return

  try {
    const { startApp } = await import('./app')
    startApp()
  } catch (error) {
    renderBootFailure(error)
  }
}

void start()
