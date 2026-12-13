# LX3 视频写入器

把任意视频变成"松下 DMC-LX3 自己拍的" MOV + JPG，写进相机的 SD 卡，
相机播放模式里就能看到缩略图、能播放、有声音。

只针对 **DMC-LX3（固件 2.x）** 验证过；其它松下机型结构可能不同。

## 怎么用

1. 双击「启动 LX3 Writer.bat」（第一次用先双击「安装依赖.bat」）。
2. 把视频文件拖进窗口上方的大方框（也可以点它选文件）。
3. 选相机卡（插着卡点"刷新"就会出现，形如 `G:\ 109_PANA`）。
4. 画质：标准 / 高 / 压缩。缩略图亮度默认 1.10 倍，觉得暗可以往右拉。
5. 点「写入相机卡」。写完后先把卡安全弹出，再插回相机。

## 输出是什么

* `P1xxNNNN.MOV` —— 1280×720 / 24fps 的 Motion JPEG，16 kHz 单声道 PCM，
  容器结构完全照相机自己的写法（mdat 在前、12 帧一块、moov 在尾）。
* `P1xxNNNN.JPG` —— 配对封面图，Exif 复用相机原片的（MakerNote 全保留），
  内嵌缩略图换成视频第一帧，**必须是 4:2:2**，否则相机 12 宫格里是黑的。

编号自动接在该文件夹现有最大号后面（比如卡上到 P1090471，新文件就是 P1090472）。
不会覆盖任何已有文件，也不动卡上原有的照片。

## 关于模板（仓库里没有 templates/）

程序需要一对"真实 LX3 拍出来的" `.MOV` + `.JPG` 当模板（容器结构和 Exif 都从里面抄）。
`core.py` 的 `find_templates()` **优先用你卡上现成的一对真实文件**，只有卡上找不到时才用
程序目录下的 `templates/template.mov` + `template.jpg`。

**本仓库不附带模板文件**，原因很简单：模板就是一段真实的拍摄素材，放上来等于公开
别人的照片和视频。用自己的卡当模板也更正确 —— 写出来的文件带的是你本人相机的 Exif。

所以：

* 卡上已经有 LX3 拍的东西 → 直接用，不用管模板；
* 卡是全新的空卡 → 先在相机上**拍一张照片、录一段视频**，再回来写入。

如果你确实想要一份固定的本地模板，自己建 `templates/` 目录，把任意一对
`P1xxxxxx.MOV` + `P1xxxxxx.JPG` 改名成 `template.mov` / `template.jpg` 放进去即可。

## 依赖

```bat
python -m pip install --upgrade pillow imageio-ffmpeg tkinterdnd2
```

需要 Python 3.10+，Windows。

## 文件说明

| 文件 | 作用 |
|---|---|
| `app.pyw` | 图形界面 |
| `core.py` | 编码 + 封装 + 封面（也可命令行用：`python core.py 视频.mp4 --card "G:\DCIM\109_PANA"`） |
| `启动 LX3 Writer.bat` | 启动器 |
| `安装依赖.bat` | 安装 pillow / imageio-ffmpeg / tkinterdnd2 |

## 已知限制

* 只针对 DMC-LX3（固件 2.x）验证过。
* 固定输出 1280×720 / 24fps —— 这是 LX3 的最高视频档。
* 相机的历史文件是 4GB 卡，注意剩余空间；软件会在写入前检查。
* 相机只认 `DCIM\xxx_PANA` 里的 `P1xxxxxx` 命名，别手动改名。

## 许可证

GPL-2.0，见 [LICENSE](LICENSE)。
