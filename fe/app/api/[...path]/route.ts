import type { NextRequest } from "next/server";

type RouteContext = { params: Promise<{ path: string[] }> };

// fetch 실패 원인을 구분한다. 예전에는 모든 실패를 "Backend connection failed" 하나로 바꿔
// 백엔드가 꺼진 것인지, 응답이 늦은 것인지, 도중에 끊긴 것인지 알 수 없었다.
function describeFailure(error: unknown) {
  const cause = (error as { cause?: { code?: string } })?.cause;
  const code = cause?.code ?? (error as { code?: string })?.code ?? "";
  if (code === "ECONNREFUSED" || code === "ENOTFOUND" || code === "EAI_AGAIN") {
    return { code: "BACKEND_UNAVAILABLE", message: "백엔드에 연결할 수 없습니다. 백엔드 컨테이너가 꺼져 있거나 재시작 중입니다. (docker compose ps / docker compose logs backend 확인)" };
  }
  if (code === "UND_ERR_HEADERS_TIMEOUT" || code === "UND_ERR_BODY_TIMEOUT" || code === "ETIMEDOUT") {
    return { code: "BACKEND_TIMEOUT", message: "백엔드 응답이 너무 오래 걸려 연결을 끊었습니다. 큰 폴더나 파일을 처리 중일 수 있습니다." };
  }
  if (code === "ECONNRESET" || code === "UND_ERR_SOCKET" || code === "EPIPE") {
    return { code: "BACKEND_DISCONNECTED", message: "처리 도중 백엔드 연결이 끊겼습니다. 메모리 부족 등으로 백엔드가 재시작됐을 수 있습니다. (docker compose logs backend 확인)" };
  }
  return { code: "BACKEND_UNAVAILABLE", message: `백엔드 연결에 실패했습니다.${code ? ` (${code})` : ""}` };
}

async function proxy(request: NextRequest, context: RouteContext) {
  const { path } = await context.params;
  const backend = (process.env.AGENT_BACKEND_URL ?? "http://127.0.0.1:7575").replace(/\/$/, "");
  const target = `${backend}/api/${path.map(encodeURIComponent).join("/")}${request.nextUrl.search}`;
  const headers = new Headers(request.headers);
  headers.delete("connection");
  headers.delete("host");
  try {
    const response = await fetch(target, {
      method: request.method,
      headers,
      body: ["GET", "HEAD"].includes(request.method) ? undefined : await request.arrayBuffer(),
      cache: "no-store",
      redirect: "manual",
    });
    const responseHeaders = new Headers(response.headers);
    responseHeaders.delete("content-encoding");
    responseHeaders.delete("content-length");
    responseHeaders.delete("transfer-encoding");
    return new Response(response.body, {
      status: response.status,
      statusText: response.statusText,
      headers: responseHeaders,
    });
  } catch (error) {
    const failure = describeFailure(error);
    // docker compose logs frontend 에서 원인을 볼 수 있도록 남긴다
    console.error(`[proxy] ${request.method} /api/${path.join("/")} -> ${failure.code}`, error);
    return Response.json(
      { error: { ...failure, retryable: true } },
      { status: failure.code === "BACKEND_TIMEOUT" ? 504 : 502 },
    );
  }
}

export const dynamic = "force-dynamic";
export { proxy as GET, proxy as POST, proxy as PUT, proxy as PATCH, proxy as DELETE };
