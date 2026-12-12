# DJI Air 3 官方 LUT 放置區

如果你使用 **DJI Air 3 的 10-bit D-Log M** 拍攝，強烈建議放入 DJI 官方的還原 LUT，色彩還原會最準確：

1. 前往 DJI 官網的 **DJI Air 3 下載專區**（搜尋 `DJI Air 3 D-Log M to Rec.709 LUT`）。
2. 解壓縮後，將 `.cube` 檔案重新命名並放到本資料夾：
   ```
   drone_editor/luts/DJI_Air3_DLogM_to_Rec709.cube
   ```
3. 如果尚未放入官方 `.cube` 檔案，程式仍可正常運作——會自動切換成內建的 **D-Log M 近似還原曲線**，並在終端機提示你。

> **自訂風格 LUT**：你也可以把任何喜歡的電影感 `.cube` 檔放到此資料夾，並在 `drone_editor/config.yaml` 的 `luts.creative_lut` 填入路徑即可套用。
