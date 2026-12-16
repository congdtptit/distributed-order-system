import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { type BranchId, branchApi } from "../../api/branch";
import { ApiError } from "../../api/http";
import { inventoryApi } from "../../api/inventory";
import { kitchenApi } from "../../api/kitchen";
import { clock, StatusBadge } from "../../components/common";
import {
  INVENTORY_STATUS,
  KITCHEN_STATUS,
  ORDER_STATUS,
  reasonLabel,
  SEND_STATE,
} from "../../labels";
import { Badge, Dialog } from "../../ui";

async function readTrace<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

export function OrderTraceDialog({
  branch,
  orderId,
  onClose,
}: {
  branch: BranchId;
  orderId: string;
  onClose: () => void;
}) {
  const source = useQuery({
    queryKey: ["order-trace", branch, orderId, "source"],
    queryFn: () => readTrace(branchApi(branch).orderTrace(orderId)),
  });
  const stock = useQuery({
    queryKey: ["order-trace", branch, orderId, "inventory"],
    queryFn: () => readTrace(inventoryApi.orderTrace(orderId)),
  });
  const kitchen = useQuery({
    queryKey: ["order-trace", branch, orderId, "kitchen"],
    queryFn: () => readTrace(kitchenApi.orderTrace(orderId)),
  });
  const order = source.isSuccess ? source.data : undefined;
  const decision = stock.isSuccess && stock.data?.origin_branch === branch ? stock.data : null;
  const ticket =
    kitchen.isSuccess && (!kitchen.data?.origin_branch || kitchen.data.origin_branch === branch)
      ? kitchen.data
      : null;

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title="Truy vết đơn"
      description={`${branch} · ${orderId}`}
      className="max-h-[calc(100dvh-2rem)] max-w-lg overflow-y-auto"
    >
      <ol className="divide-y divide-line rounded-lg border border-line">
        <TraceStep title="POS lưu đơn" time={order?.created_at}>
          {order ? (
            <StatusBadge code={order.status} table={ORDER_STATUS} />
          ) : (
            <Evidence query={source} />
          )}
        </TraceStep>
        <TraceStep title="Outbox gửi đơn" time={order?.sent_at}>
          {order ? (
            order.send_state === "DA_GUI" || order.sent_at ? (
              <Badge tone="green">Kafka đã xác nhận</Badge>
            ) : (
              <Badge tone="gray">
                {order.send_state
                  ? SEND_STATE[order.send_state as keyof typeof SEND_STATE]
                  : "Đã bỏ mục gửi"}
              </Badge>
            )
          ) : (
            <Evidence query={source} />
          )}
        </TraceStep>
        <TraceStep title="Kho xử lý nguyên liệu" time={decision?.decided_at}>
          {decision ? (
            <>
              <StatusBadge code={decision.status} table={INVENTORY_STATUS} />
              {decision.handled_by && (
                <span className="font-mono text-xs">{decision.handled_by}</span>
              )}
              {decision.reason && <span className="text-xs">{reasonLabel(decision.reason)}</span>}
            </>
          ) : (
            <Evidence query={stock} />
          )}
        </TraceStep>
        <TraceStep title="Bếp xử lý phiếu" time={ticket?.updated_at} timeLabel="Cập nhật">
          {ticket ? (
            <>
              <StatusBadge code={ticket.status} table={KITCHEN_STATUS} />
              {ticket.close_reason && (
                <span className="text-xs">{reasonLabel(ticket.close_reason)}</span>
              )}
            </>
          ) : (
            <Evidence query={kitchen} />
          )}
        </TraceStep>
      </ol>
    </Dialog>
  );
}

function Evidence({ query }: { query: { isPending: boolean; isError: boolean } }) {
  return query.isPending ? (
    <Badge tone="gray">Đang tra cứu</Badge>
  ) : query.isError ? (
    <Badge tone="orange">Không đọc được</Badge>
  ) : (
    <Badge tone="gray">Chưa ghi nhận</Badge>
  );
}

function TraceStep({
  title,
  time,
  timeLabel,
  children,
}: {
  title: string;
  time?: string | null | undefined;
  timeLabel?: string;
  children: ReactNode;
}) {
  return (
    <li className="flex flex-wrap items-center justify-between gap-2 px-3 py-3">
      <div className="space-y-0.5">
        <p className="text-sm font-medium text-ink">{title}</p>
        {time && (
          <time dateTime={time} className="font-mono text-xs text-ink-secondary">
            {timeLabel ? `${timeLabel} ` : ""}
            {clock(time)}
          </time>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2 text-ink-secondary">{children}</div>
    </li>
  );
}
