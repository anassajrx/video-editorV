import { NextResponse } from "next/server";
import { guard } from "@/lib/auth";
import { list } from "@/lib/drive";

export const dynamic = "force-dynamic";

// The newest videos in the user's Drive (for the picker).
export async function GET(req: Request) {
  const no = await guard(); if (no) return no;
  const audio = new URL(req.url).searchParams.get("kind") === "audio";
  try {
    const q = audio
      ? "(mimeType contains 'audio/' or name contains '.wav' or name contains '.m4a' or name contains '.mp3' or name contains '.WAV') and trashed = false"
      : "mimeType contains 'video/' and trashed = false";
    const files = await list(q, "files(id,name,size,mimeType,createdTime,modifiedTime)", "modifiedTime desc", 40);
    return NextResponse.json({ files });
  } catch (e) {
    return NextResponse.json({ error: String(e) }, { status: 500 });
  }
}
