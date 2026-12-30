import type { FormatMap, Target, Unavailable } from './types'

/**
 * Every opt-in second way to reach a format ("Use LiteParse"), whatever file it is for, so
 * the checkboxes can show before a file is chosen. A file type's first route to a format is
 * that format's button, any later one is a variant. The LLM tab's routes don't count.
 */
export function variantsIn(formats: FormatMap): (Target | Unavailable)[] {
  const variants = new Map<string, Target | Unavailable>()
  for (const routes of [...Object.values(formats.byExtension), ...Object.values(formats.unavailable)]) {
    const seen = new Set<string>()
    for (const route of routes) {
      if (route.group) continue
      if (seen.has(route.ext)) variants.set(route.id, route)
      seen.add(route.ext)
    }
  }
  return [...variants.values()]
}
