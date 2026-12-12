import { useId, useRef } from 'react'
import Markdown from 'react-markdown'
import { version } from '../package.json'
import { getLocale, t } from './i18n'

function readEntry(section: string) {
  const [heading, ...lines] = section.trim().split('\n')
  const [title, date] = heading.split(' - ', 2)
  return { title, date, notes: lines.join('\n').trim() }
}

const releases = __CARLO_CHANGELOG__.replaceAll('\r\n', '\n').split('\n## ').slice(1).map(section => {
  const [release, ...builds] = section.split('\n### ')
  return { ...readEntry(release), builds: builds.map(readEntry) }
}).filter(release => release.notes || release.builds.length)

function ReleaseDate({ date }: { date: string }) {
  return <time dateTime={date}>{new Date(date).toLocaleDateString(getLocale(), {
    dateStyle: 'medium', timeZone: 'UTC',
  })}</time>
}

export function BuildFooter() {
  const { VITE_CARLO_BUILD_NUMBER: build, VITE_CARLO_BUILD_TIME: builtAt,
    VITE_CARLO_BUILD_REVISION: revision, VITE_CARLO_BUILD_DIRTY: dirty } = import.meta.env
  const dialog = useRef<HTMLDialogElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const titleId = useId()

  function openHistory() {
    const node = dialog.current
    if (!node || node.open) return
    if (node.showModal) node.showModal()
    else node.open = true
  }

  function closeHistory() {
    const node = dialog.current
    if (node?.close) node.close()
    else if (node) node.open = false
    trigger.current?.focus()
  }

  return <>
    <footer className="app-footer" aria-label={t('app.build_information')}>
      <button type="button" className="app-version" ref={trigger} aria-haspopup="dialog" onClick={openHistory}>
        {t('app.carlo')} {version}
      </button>
      <span>{build ? t('app.build_number', { build }) : t('app.build_local')}</span>
      {revision && <code>{revision}</code>}
      {dirty && <span>{t('app.build_local_changes')}</span>}
      {builtAt && <time dateTime={builtAt}>
        {new Date(builtAt).toLocaleString(getLocale(), { dateStyle: 'medium', timeStyle: 'short' })}
      </time>}
    </footer>
    <dialog ref={dialog} className="modal-panel release-history" aria-labelledby={titleId}
      onCancel={event => { event.preventDefault(); closeHistory() }}>
      <header>
        <h2 id={titleId}>{t('app.release_history')}</h2>
        <button type="button" onClick={closeHistory}>{t('app.close_release_history')}</button>
      </header>
      <div className="release-history-content">
        {releases.map(release => <section key={release.title}>
          <div className="release-heading">
            <h3>{release.title === 'Unreleased' ? t('app.release_unreleased') : release.title.replace('[', '').replace(']', '')}</h3>
            {release.date && <ReleaseDate date={release.date} />}
          </div>
          {release.notes && <Markdown>{release.notes}</Markdown>}
          {!!release.builds.length && <ol className="release-timeline" role="list">
            {release.builds.map(entry => {
              const entryBuild = entry.title.startsWith('Build ') ? entry.title.slice(6) : undefined
              const current = Boolean(build && entryBuild === build && release.title === `[${version}]`)
              return <li key={entry.title} aria-current={current || undefined}>
                <div className="release-heading">
                  <h4>{entryBuild ? t('app.build_number', { build: entryBuild }) : entry.title}</h4>
                  {entry.date && <ReleaseDate date={entry.date} />}
                  {current && <span>{t('app.release_current_build')}</span>}
                </div>
                <Markdown>{entry.notes}</Markdown>
              </li>
            })}
          </ol>}
        </section>)}
      </div>
    </dialog>
  </>
}
