'use client'

const databaseName = 'mathagent-browser-installation'
const storeName = 'installation'
const installationKey = 'id'
const installationPattern = /^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$/

/** Each tab uses the same readwrite transaction, including initial creation. */
export function getBrowserInstallation(): Promise<string> {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined' || typeof crypto === 'undefined' || !crypto.getRandomValues) {
      reject(new Error('浏览器安全存储不可用，无法验证登录状态'))
      return
    }
    let open: IDBOpenDBRequest
    try { open = indexedDB.open(databaseName, 1) } catch {
      reject(new Error('浏览器安全存储不可用，无法验证登录状态'))
      return
    }
    open.onupgradeneeded = () => { open.result.createObjectStore(storeName) }
    open.onerror = () => reject(new Error('浏览器安全存储不可用，无法验证登录状态'))
    open.onblocked = () => reject(new Error('浏览器安全存储被阻塞，无法验证登录状态'))
    open.onsuccess = () => {
      const db = open.result
      db.onversionchange = () => db.close()
      try {
        const transaction = db.transaction(storeName, 'readwrite')
        const store = transaction.objectStore(storeName)
        const request = store.get(installationKey)
        let value: string | undefined
        request.onsuccess = () => {
          try {
            if (request.result === undefined) {
              const bytes = crypto.getRandomValues(new Uint8Array(32))
              value = btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
              store.put(value, installationKey)
            } else if (typeof request.result === 'string' && installationPattern.test(request.result)) {
              value = request.result
            } else {
              transaction.abort()
            }
          } catch {
            transaction.abort()
          }
        }
        transaction.oncomplete = () => {
          db.close()
          if (value) resolve(value)
          else reject(new Error('浏览器安全存储无效'))
        }
        transaction.onabort = transaction.onerror = () => { db.close(); reject(new Error('浏览器安全存储不可用或无效，无法验证登录状态')) }
      } catch {
        db.close()
        reject(new Error('浏览器安全存储不可用，无法验证登录状态'))
      }
    }
  })
}
