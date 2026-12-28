/**
 * 聊天消息气泡组件
 * 组合展示用户问题、多轮改写提示、执行流程、安全 SQL 预览和结果表格/图表
 */
import { Bot, Code2, Copy, CornerDownRight, UserRound } from "lucide-react";
import { useState } from "react";
import { ResultTable } from "./ResultTable";
import { StepRail } from "./StepRail";
import { cn, formatTime, toClipboardText } from "../lib/format";
import type { ChatMessage } from "../types/agent";

export function MessageBubble({ message }: { message: ChatMessage }) {
  const isUser = message.role === "user";
  const [showSql, setShowSql] = useState(false);

  const copy = async () => {
    const text = message.result ? toClipboardText(message.result) : message.content;
    await navigator.clipboard.writeText(text);
  };

  const copySql = async () => {
    if (message.sql) {
      await navigator.clipboard.writeText(message.sql);
    }
  };

  return (
    <article className={cn("group flex gap-3", isUser && "justify-end")}>
      {!isUser && (
        <div className="mt-1 grid h-9 w-9 shrink-0 place-items-center rounded-full bg-ink text-parchment">
          <Bot className="h-4 w-4" aria-hidden="true" />
        </div>
      )}

      <div className={cn("max-w-[920px] flex-1", isUser && "flex max-w-[760px] justify-end")}>
        <div
          className={cn(
            "relative border px-5 py-4 shadow-line",
            isUser
              ? "border-ink/80 bg-ink text-parchment"
              : "border-ink/10 bg-[#fffaf1]/78 text-ink backdrop-blur",
          )}
        >
          <div className="flex items-start justify-between gap-3">
            <p className="whitespace-pre-wrap text-[15px] leading-7">{message.content}</p>
            {!isUser && message.status !== "streaming" && (
              <button
                type="button"
                onClick={copy}
                className="shrink-0 rounded-full p-1.5 text-ink/45 opacity-0 outline-none transition hover:bg-ink/5 hover:text-ink focus:opacity-100 focus:ring-2 focus:ring-moss/40 group-hover:opacity-100"
                title="复制"
                aria-label="复制"
              >
                <Copy className="h-4 w-4" aria-hidden="true" />
              </button>
            )}
          </div>

          {!isUser && message.rewrittenQuery && (
            <div className="mt-2.5 flex items-center gap-1.5 border border-moss/25 bg-moss/10 px-3 py-1.5 text-xs text-moss">
              <CornerDownRight className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>多轮上下文改写：{message.rewrittenQuery}</span>
            </div>
          )}

          {message.error && (
            <div className="mt-3 border border-tomato/30 bg-tomato/10 px-3 py-2 text-sm text-tomato">
              {message.error}
            </div>
          )}

          {!isUser && <StepRail steps={message.steps} />}

          {!isUser && message.sql && (
            <div className="mt-3 border border-ink/10 bg-[#f6efe2]/80">
              <div className="flex items-center justify-between px-3 py-2 text-xs text-ink/65">
                <button
                  type="button"
                  onClick={() => setShowSql((v) => !v)}
                  className="flex items-center gap-1.5 font-medium text-ink/80 transition hover:text-ink"
                >
                  <Code2 className="h-3.5 w-3.5 text-moss" aria-hidden="true" />
                  {showSql ? "收起执行 SQL" : "查看安全校验后的 SQL"}
                </button>
                <button
                  type="button"
                  onClick={copySql}
                  className="flex items-center gap-1 text-ink/55 transition hover:text-ink"
                >
                  <Copy className="h-3 w-3" aria-hidden="true" />
                  复制 SQL
                </button>
              </div>
              {showSql && (
                <pre className="overflow-x-auto border-t border-ink/10 bg-ink px-3.5 py-3 text-xs leading-6 text-parchment/95">
                  <code>{message.sql}</code>
                </pre>
              )}
            </div>
          )}

          {!isUser && message.result !== undefined && <ResultTable data={message.result} />}

          <div
            className={cn(
              "mt-3 text-xs",
              isUser ? "text-parchment/55" : "text-ink/45",
            )}
          >
            {formatTime(message.createdAt)}
          </div>
        </div>
      </div>

      {isUser && (
        <div className="mt-1 grid h-9 w-9 shrink-0 place-items-center rounded-full bg-moss text-white">
          <UserRound className="h-4 w-4" aria-hidden="true" />
        </div>
      )}
    </article>
  );
}
