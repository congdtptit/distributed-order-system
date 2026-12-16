import { useQueries } from "@tanstack/react-query";
import { INVENTORY_INSTANCES, inventoryApi } from "../../api/inventory";
import { isQueryDown, isQueryInitialLoading } from "../../components/common";
import { Badge, Panel } from "../../ui";

export function InventoryReadinessPanel() {
  const queries = useQueries({
    queries: INVENTORY_INSTANCES.map(({ name, path }) => ({
      queryKey: ["inventory", "readiness", name],
      queryFn: () => inventoryApi.readiness(path),
    })),
  });
  const instances = INVENTORY_INSTANCES.map(({ name }, index) => {
    const query = queries[index];
    const pending = !query || isQueryInitialLoading(query);
    const details = query && !isQueryDown(query) ? query.data : undefined;
    const ready = Boolean(details?.database && details.consumer && details.outbox);
    return { name, pending, details, ready };
  });
  const ready = instances.filter((instance) => instance.ready).length;
  const pending = instances.some((instance) => instance.pending);

  return (
    <Panel
      title="Tiến trình Kho"
      actions={
        <>
          <Badge tone="gray">
            {ready}/{instances.length} tiến trình Kho sẵn sàng
          </Badge>
          {pending ? (
            <Badge tone="gray">Đang kiểm tra</Badge>
          ) : ready === instances.length ? (
            <Badge tone="green">Đủ dự phòng</Badge>
          ) : ready > 0 ? (
            <Badge tone="orange">Vẫn phục vụ, giảm dự phòng</Badge>
          ) : (
            <Badge tone="red">Kho chưa sẵn sàng</Badge>
          )}
        </>
      }
    >
      <ul className="grid gap-3 sm:grid-cols-2">
        {instances.map(({ name, pending: checking, details, ready: available }) => (
          <li key={name} className="rounded-lg border border-line p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-mono text-sm font-semibold text-ink">{name}</span>
              {checking ? (
                <Badge tone="gray">Đang kiểm tra</Badge>
              ) : available ? (
                <Badge tone="green">Sẵn sàng</Badge>
              ) : details ? (
                <Badge tone="orange">Chưa sẵn sàng</Badge>
              ) : (
                <Badge tone="red">Mất phản hồi</Badge>
              )}
            </div>
            {details && (
              <p className="mt-2 text-xs text-ink-secondary">
                PostgreSQL {details.database ? "phản hồi" : "lỗi"} · Kafka{" "}
                {details.consumer ? "đã nhận phân vùng" : "chưa xác nhận phân vùng"} · Outbox{" "}
                {details.outbox ? "đang chạy" : "dừng"}
              </p>
            )}
          </li>
        ))}
      </ul>
    </Panel>
  );
}
