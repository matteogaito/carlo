import { useEffect, useState } from 'react'
import type { Api, DiscoveryBinary } from './api'
import { t } from './i18n'

type BrowserPlatform = Pick<Navigator, 'platform' | 'userAgent' | 'maxTouchPoints'> & {
  userAgentData?: {
    platform?: string
    mobile?: boolean
    getHighEntropyValues?: (hints: string[]) => Promise<{ architecture?: string; bitness?: string; wow64?: boolean }>
  }
}

export async function discoveryPlatform(browser: BrowserPlatform): Promise<DiscoveryBinary['platform'] | null> {
  const { userAgentData, userAgent, platform, maxTouchPoints } = browser
  const evidence = `${platform} ${userAgent}`
  if (userAgentData?.mobile || /android|iphone|ipod|ipad|CrOS/i.test(evidence)
      || (/Mac/i.test(platform) && maxTouchPoints > 1)) return null

  const hints = await userAgentData?.getHighEntropyValues?.(['architecture', 'bitness', 'wow64']).catch(() => undefined)
  const os = userAgentData?.platform || evidence
  if (/mac/i.test(os)) return hints?.architecture === 'x86' ? null : 'darwin-arm64'
  if (hints?.architecture === 'arm' || /aarch64|arm64|armv\d|\bi[3-6]86\b/i.test(evidence)) return null
  if (hints?.bitness === '32' && !hints.wow64) return null
  if (/windows|^Win/i.test(os)) return 'windows-amd64'
  if (/linux/i.test(os)) return 'linux-amd64'
  return null
}

const platforms = {
  'darwin-arm64': 'macOS · Apple Silicon',
  'linux-amd64': 'Linux · x86-64',
  'windows-amd64': 'Windows · x86-64',
}

export function CarloDownloads({ api, refresh }: { api: Api; refresh: number }) {
  const [binaries, setBinaries] = useState<DiscoveryBinary[]>([])
  const [platform, setPlatform] = useState<DiscoveryBinary['platform'] | null>(null)

  useEffect(() => {
    let active = true
    void api.listDiscoveryBinaries().then(data => { if (active) setBinaries(data) }).catch(() => {
      if (active) setBinaries([])
    })
    return () => { active = false }
  }, [api, refresh])

  useEffect(() => {
    let active = true
    void discoveryPlatform(navigator).then(value => { if (active) setPlatform(value) })
    return () => { active = false }
  }, [])

  if (!binaries.length) return null
  const recommended = binaries.find(binary => binary.platform === platform)
  const others = binaries.filter(binary => binary !== recommended)
  return <section className="carlo-downloads" aria-labelledby="carlo-downloads-title">
    <h2 id="carlo-downloads-title">{t('app.carlo')}</h2>
    <details open>
      <summary>{t('downloads.discovery')}</summary>
      <p>{t('downloads.discovery_description')}</p>
      {recommended && <a className="download-link" href={recommended.url} download={recommended.name}>
        {t('downloads.discovery_for', { platform: platforms[recommended.platform] })}
      </a>}
      {!!others.length && <details className="carlo-downloads-platforms" open={recommended ? undefined : true}>
        <summary>{t(recommended ? 'downloads.discovery_other_platforms' : 'downloads.discovery_platforms')}</summary>
        <ul>{others.map(binary => <li key={binary.platform}>
          <a href={binary.url} download={binary.name}>{platforms[binary.platform]}</a>
        </li>)}</ul>
      </details>}
    </details>
  </section>
}
