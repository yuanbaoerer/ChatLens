import { useCallback, useEffect, useRef, useState } from "react";
import { call } from "./native";
import { Button } from "@/components/ui/button";
import { ImagePreview } from "@/components/ui/image-preview";

let queue: Promise<any> = Promise.resolve();

export function LocalMediaPreview({ hint, onRefresh, refreshing=false }: { hint: any;onRefresh?:()=>Promise<boolean|void>;refreshing?:boolean }) {
  const holder = useRef<HTMLDivElement>(null);
  const [result, setResult] = useState<any>(null),
    [attempt, setAttempt] = useState(0),
    [photoRevision, setPhotoRevision] = useState(0);
  const [changing, setChanging] = useState(false);
  const reloadPhotos = useCallback(() => {
    setAttempt(0);
    setPhotoRevision((value) => value + 1);
  }, []);
  const changePhoto = async (action: "choose_photo" | "unlink_photo") => {
    setChanging(true);
    try {
      const response = await call(action, { ...hint, photo_id: result.photo_id, photo_epoch: result.photo_epoch });
      if (!response.cancelled) reloadPhotos();
    } catch (error) {
      setResult({ ...result, notice: (error as Error).message });
    } finally {
      setChanging(false);
    }
  };
  useEffect(() => {
    window.addEventListener("moect-local-photos-changed", reloadPhotos);
    return () => window.removeEventListener("moect-local-photos-changed", reloadPhotos);
  }, [reloadPhotos]);
  useEffect(() => {
    let cancelled = false,
      started = false;
    setResult(null);
    const start = () => {
      if (started) return;
      started = true;
      const job = queue
        .catch(() => {})
        .then(() => {
          if (cancelled) throw new Error("cancelled");
          return call("preview_media", { ...hint, retry: attempt > 0 });
        });
      queue = job.then(
        () => undefined,
        () => undefined,
      );
      job
        .then((value) => {
          if (!cancelled) setResult(value);
        })
        .catch((error) => {
          if (!cancelled) setResult({ notice: error.message });
        });
    };
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          observer.disconnect();
          start();
        }
      },
      { rootMargin: "120px" },
    );
    if (holder.current) observer.observe(holder.current);
    return () => {
      cancelled = true;
      observer.disconnect();
    };
  }, [hint.scope, hint.session, hint.shard, hint.local_id, hint.server_id, attempt, photoRevision]);
  return (
    <div ref={holder} className="mt-2 min-h-10 max-w-full">
      {!result && (
        <div className="rounded-xl bg-muted/50 px-4 py-5 text-xs text-muted-foreground">
          正在读取本地{hint.kind === "file" ? "音频" : hint.kind === "voice" ? "语音" : "图片 / 表情"}…
        </div>
      )}
      {result?.url && result.kind === "image" && (
        <ImagePreview
          src={result.url}
          alt={hint.kind === "emoji" ? "微信表情" : "微信图片"}
          thumbnailClassName={hint.kind === "emoji" ? "max-w-40 max-h-40 object-contain" : "max-w-full max-h-80 object-contain"}
          nested
        />
      )}
      {result?.url && result.kind === "audio" && (
        <audio
          controls
          preload="metadata"
          src={result.url}
          className="max-w-full"
          onError={() => setResult({ notice: "无法播放这个音频，请导出后查看。" })}
        />
      )}
      {result?.notice && (
        <p className="mt-1 text-xs text-muted-foreground whitespace-pre-wrap">
          {result.notice}
        </p>
      )}
      {result && !result.url && (
        <Button
          variant="ghost"
          size="sm"
          className="mt-1 text-xs"
          disabled={refreshing || changing}
          onClick={async()=>{
            if(hint.kind==='voice'&&onRefresh){
              const pending=await onRefresh()
              if(pending)return
            }
            setAttempt((value)=>value+1)
          }}
        >
          重试读取
        </Button>
      )}
      {hint.kind === "image" && result?.photo_id && (
        <>
          <Button variant="ghost" size="sm" className="mt-1 text-xs" disabled={changing || refreshing}
            title="为这条消息选择本地图片，重新导出时使用，仅本次连接有效"
            onClick={() => changePhoto("choose_photo")}>
            {result.linked ? "更换图片" : "选择本地图片"}
          </Button>
          {result.linked && (
            <Button variant="ghost" size="sm" className="mt-1 text-xs" disabled={changing || refreshing}
              onClick={() => changePhoto("unlink_photo")}>取消关联</Button>
          )}
        </>
      )}
    </div>
  );
}
