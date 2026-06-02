export default async function globalTeardown() {
  console.log('Starting global teardown for E2E tests...')
  
  const backendProcess = (global as any).__BACKEND_PROCESS__
  
  if (backendProcess) {
    console.log('Killing backend process...')
    backendProcess.kill('SIGINT') // Try graceful shutdown first
    
    await new Promise<void>((resolve) => {
      setTimeout(() => {
        if (!backendProcess.killed) {
          backendProcess.kill('SIGKILL')
        }
        resolve()
      }, 2000)
    })
    console.log('Backend process killed.')
  }
}
