import type { ExceptionRegister } from '../../shared/exception-register'
import { isFootingOpen } from './footing-exceptions'
import { reviewFootingExceptions } from './review'
import { formatBinderPageLabel, numbering, type Session } from './session'

/**
 * Only the facts printed in the two internal worksheets leave the binder model.
 * The register lists open findings; dispositioned ones stay in the binder record.
 */
export function exceptionRegister(session: Session): ExceptionRegister {
  const numbered = numbering(session).enabled
  const exceptions = reviewFootingExceptions(session).filter(isFootingOpen).map(item => {
    const index = item.pageNumber === null ? null : item.pageNumber - 1
    const label = index === null ? null : numbered ? formatBinderPageLabel(session, index) :
      session.pages[index].sourceLabel ?? null
    return {
      id: item.id, location: item.removedPage ? 'removed' as const :
        item.pageNumber === null ? 'unavailable' as const : 'current' as const,
      pageNumber: item.removedPage?.pageNumber ?? item.pageNumber,
      pageLabel: item.removedPage?.label ?? label,
      detail: item.detail, created: item.created, actor: item.actor, author: item.author ?? null,
      followUps: item.followUps.map(({ reason, by, at, actor }) => ({ reason, by, at, actor }))
    }
  })
  return { exceptions }
}
