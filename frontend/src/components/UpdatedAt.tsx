
/** 「数据更新于 …」小字（北京时间） */
export function UpdatedAt({ data }: { data: any }) {
  if (!data?.generated_at) return null
  return (
    <span className="text-[11px] text-stone-400" title={data.cache_note || ''}>
      数据更新于 {data.generated_at}（北京时间）{data.from_cache ? ' · 缓存' : ' · 本次重算'}
    </span>
  )
}
