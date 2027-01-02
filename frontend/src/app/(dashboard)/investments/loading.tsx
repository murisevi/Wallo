export default function InvestmentsLoading() {
  return (
    <div className="space-y-6 pb-16">
      <div className="flex items-center justify-between">
        <div className="space-y-2">
          <div className="movil:hidden h-8 w-44 animate-pulse rounded-full bg-[#f3f4f3]" />
          <div className="h-4 w-36 animate-pulse rounded-full bg-[#edeeed]" />
        </div>
        <div className="flex gap-2">
          <div className="h-9 w-28 animate-pulse rounded-full bg-[#f3f4f3]" />
          <div className="h-9 w-24 animate-pulse rounded-full bg-[#f3f4f3] movil:hidden" />
        </div>
      </div>

      <div className="flex gap-2">
        {Array.from({ length: 5 }, (_, i) => (
          <div
            key={i}
            className="h-9 w-24 animate-pulse rounded-full bg-[#f3f4f3]"
          />
        ))}
      </div>

      <div className="animate-pulse rounded-3xl bg-white p-6 shadow-card">
        <div className="h-4 w-40 rounded-full bg-[#edeeed]" />
        <div className="mt-3 h-10 w-56 rounded-full bg-[#f3f4f3]" />
        <div className="mt-6 h-64 w-full rounded-2xl bg-[#f3f4f3]" />
      </div>

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        {Array.from({ length: 4 }, (_, i) => (
          <div
            key={i}
            className="animate-pulse rounded-2xl bg-white p-5 shadow-card"
          >
            <div className="h-3 w-20 rounded-full bg-[#edeeed]" />
            <div className="mt-3 h-6 w-28 rounded-full bg-[#f3f4f3]" />
          </div>
        ))}
      </div>
    </div>
  );
}
