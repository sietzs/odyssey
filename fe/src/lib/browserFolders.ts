import { client } from "@/lib/api";

type DirectoryPickerWindow = Window & {
  showDirectoryPicker?: (options: { mode: "read" | "readwrite"; startIn?: FileSystemDirectoryHandle; id: string }) => Promise<FileSystemDirectoryHandle>;
};

const directories = new Map<string, FileSystemDirectoryHandle>();

// onPicked fires once the user has chosen a folder, so the caller can show progress for
// the slow part (finding that folder among the mounted paths) and not for the dialog itself.
export async function pickBrowserFolder(onPicked?: () => void) {
  const picker = (window as DirectoryPickerWindow).showDirectoryPicker;
  if (!picker) {
    const chosen = await client.pickFolder();
    onPicked?.();
    return chosen;
  }
  // Invoke before the first await: the native dialog requires the user's click.
  const directory = await picker.call(window, { mode: "readwrite", id: "odyssey-workspace" });
  onPicked?.();
  const token = crypto.randomUUID().replaceAll("-", "");
  const marker = `.odyssey-folder-${token}.tmp`;
  // Browsers do not expose absolute paths. A temporary nonce proves which mounted
  // directory was selected, including when several projects have the same name.
  const file = await directory.getFileHandle(marker, { create: true });
  try {
    const writer = await file.createWritable();
    try { await writer.write(token); } finally { await writer.close(); }
    const selected = await client.resolveFolder(directory.name, token);
    directories.set(selected.path, directory);
    return { cancelled: false, ...selected };
  } finally {
    await directory.removeEntry(marker);
  }
}

export async function showBrowserFolder(path: string, relativeFolder: string) {
  const picker = (window as DirectoryPickerWindow).showDirectoryPicker;
  if (!picker) return false;
  let directory = directories.get(path);
  if (!directory) throw new Error("‘탐색기로 열기’에서 이 작업 폴더를 한 번 선택하면 Windows 폴더 선택창에서 위치를 볼 수 있습니다.");
  for (const name of relativeFolder.split("/").filter(Boolean)) {
    directory = await directory.getDirectoryHandle(name);
  }
  await picker.call(window, { mode: "read", startIn: directory, id: "odyssey-location" });
  return true;
}
