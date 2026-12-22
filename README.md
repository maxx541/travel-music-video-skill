# travel-music-video

把旅行素材剪成配歌短片的 Claude Code skill。給一首歌和一個素材資料夾，照拍攝順序、切在音符上，加濾鏡、漏光轉場、車內人聲和結尾圖卡。

## 安裝

```powershell
git clone https://github.com/maxx541/travel-music-video-skill "$HOME\.claude\skills\travel-music-video"
```

需要 ffmpeg 7 以上（含 vidstab）和 Python 3.11 以上：

```powershell
pip install numpy pillow
```

## 使用

在 Claude Code 說「用這首歌幫我把這趟旅行剪成音樂影片」，或輸入 `/travel-music-video`。

- `SKILL.md`：流程和審美標準
- `references/selection.md`：選片順序（主題 > 氛圍 > 敘事）和調整方法
- `references/config.md`：設定檔欄位和指令
- `references/lessons.md`：踩過的坑
- `examples/template.toml`：新專案的空白設定
- `examples/yamanashi.toml`：完整範例（只有設定，不含影片和歌）
