# Brush Bridge 免费静态官网部署说明（Cloudflare Pages / GitHub Pages）

`site/index.html` 是零外部依赖的单页静态官网，不消耗自身服务器大文件流量，非常适合国内画师通过固定链接访问并分流到网盘或 GitHub Releases。

## 1. 发布前只需修改 1 处配置

用任意文本编辑器打开 `site/index.html`，找到顶部的 `SITE_CONFIG`：

1. **`feedbackEmail`**：替换为你新注册的专用反馈邮箱。
2. **`mirrors`**：把上传好的 **123云盘 / 蓝奏云 / 夸克网盘 / 百度网盘** 分享链接填入 `url: "..."`（填入非空链接后，页面上的对应网盘按钮会自动从“准备中”变为可点击高亮状态）。
3. **赞助二维码**：将收款二维码图片重命名为 `sponsor_qr.png` 放在 `site/sponsor_qr.png`（与 `index.html` 同级），网页会自动加载显示；也可在 `sponsorLink` 填入爱发电主页地址。

## 2. 推荐方案 A：免费部署到 Cloudflare Pages（国内可直连，0 元免备案）

1. 登录 Cloudflare 控制台 → **Workers & Pages** → **Create** → **Pages** → **Connect to Git**（或直接选择 **Upload assets** 拖入 `site` 文件夹！）。
2. 若绑定 GitHub 仓库 `Askir-Deioy/brush-bridge`：
   - **Build command（构建命令）**：留空
   - **Build output directory（输出目录）**：填 `site`
3. 点击 **Save and Deploy**，10 秒即可获得永久免费的 `https://xxx.pages.dev` 官网地址（也可免费绑定自己的域名）。以后更新软件版本，只需更新网盘和 `site/index.html` 推送到 GitHub，官网就会自动刷新。

## 3. 备选方案 B：免费部署到 GitHub Pages

1. 打开 GitHub 仓库 **Settings → Pages**。
2. 使用 GitHub Actions 静态目录部署 `site/`（或将 `site/index.html` 放到独立的 `gh-pages` 分支根目录），保存后即可通过 `https://askir-deioy.github.io/brush-bridge/` 访问。
