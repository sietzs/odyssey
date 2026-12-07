import type { FileItem, Run } from "@/lib/api";

export type TreeNode = {
  name: string;
  path: string;
  file?: FileItem;
  children: TreeNode[];
};

export function buildTree(files: FileItem[]): TreeNode[] {
  const root: TreeNode = { name: "", path: "", children: [] };
  for (const file of files) {
    let parent = root;
    let path = "";
    file.path.split("/").forEach((name, index, parts) => {
      path = path ? `${path}/${name}` : name;
      let node = parent.children.find((item) => item.name === name);
      if (!node) {
        node = { name, path, children: [] };
        parent.children.push(node);
      }
      if (index === parts.length - 1 && file.kind !== "folder") node.file = file;
      parent = node;
    });
  }
  const sort = (nodes: TreeNode[]) => {
    nodes.sort((a, b) => Number(Boolean(a.file)) - Number(Boolean(b.file)) || a.name.localeCompare(b.name));
    nodes.forEach((node) => sort(node.children));
  };
  sort(root.children);
  return root.children;
}

export function fileGlyph(name: string) {
  const extension = name.split(".").pop()?.toLowerCase();
  return (
    {
      py: "◈",
      ts: "◆",
      tsx: "◆",
      js: "◇",
      jsx: "◇",
      json: "{}",
      md: "▤",
      css: "#",
      html: "<>",
      xlsx: "▦",
      docx: "▥",
      pptx: "▧",
      png: "◫",
    } as Record<string, string>
  )[extension ?? ""] ?? "·";
}

export function statusLabel(run: Run) {
  return (
    {
      queued: "출항 대기",
      running: "항해 중",
      awaiting_approval: "승인 대기",
      cancelling: "정박 중",
      succeeded: "항해 완료",
      failed: "항해 실패",
      cancelled: "중단됨",
      interrupted: "점검 필요",
    } as Record<string, string>
  )[run.status];
}

export function toolLabel(name: string) {
  return (
    {
      list_files: "항해도 목록",
      search_text: "코드 수색",
      read_file: "파일 판독",
      git_status: "Git 상태",
      git_diff: "Git 변경",
      get_current_datetime: "현재 날짜·시간",
      web_search: "웹 해역 검색",
      write_file: "파일 변경",
      apply_patch: "파일 수정",
      create_directory: "폴더 생성",
      move_path: "파일 이동",
      delete_path: "파일 삭제",
      run_command: "명령 실행",
      create_docx: "Word 보고서 생성",
      create_xlsx: "Excel 통합문서 생성",
      create_pptx: "PowerPoint 생성",
      create_chart: "차트 생성",
    } as Record<string, string>
  )[name] ?? name;
}

export function toolDetail(name: string, args: Record<string, unknown>) {
  if (name === "run_command") return Array.isArray(args.argv) ? args.argv.join(" ") : "";
  return String(args.query ?? args.path ?? args.pattern ?? args.timezone ?? "");
}

export function formatBytes(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
