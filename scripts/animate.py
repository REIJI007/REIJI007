# -*- coding: utf-8 -*-
"""为 assets/gothic-lolita.jpg 程序化生成动态壁纸（不用 AI 重绘，纯几何变形）。

图层从后到前，每层有自己的运动方式和材质"手感"：
  0  背景底板          - 永远不动（像素与原图完全一致）
     笼中鸟            - 歪头、眨眼、呼吸、小跳、抖尾、啄食；栏杆和栖木留在前面不动
  1  身体              - 呼吸（胸口、肩膀起伏），袖口和袖边荷叶边摆动
  2  蕾丝裙            - 每层荷叶边在一阵缓慢的风里整体摆动，自由边缘摆得最多
  3  饰品              - 宝石链 / 吊坠（刚性金属，慢而滞后的摆动），
                         黑色缎带（轻薄布料，快速摆动，越到末端弯得越多）
  4  头部（含手）      - 刚体微倾，随呼吸起伏；眼睛眨眼、视线瞥向一侧；
                         头发：麻花辫绕扎发点摆动（旋转 + 弯曲），长度保持不变；
                         刘海和发丝叠加多个频率，相邻发丝各自独立运动；
                         垂下的鬓发刚性跟随头部，前臂像杠杆一样跟随，
                         都不会在一条窄缝里被拉伸
                         表情：快速挑一下眉；缓慢的微笑（嘴角上扬并变宽、脸颊把下眼睑
                         往上推、眼睛眯起、淡淡的腮红）；视线瞥开时变成一侧嘴角上扬的
                         坏笑，同时挑起一侧眉毛、头再俏皮地多歪一点；短暂抿嘴并轻轻点头；
                         嘴角也随呼吸微动
图层移动后露出的细缝，用下一层预先修补（inpaint）好的底板填充。

依赖：opencv-python numpy（仅当缓存的遮罩缺失时才需要 rembg[cpu]），ffmpeg（>= 6，需带 zimg）、img2webp（apt install webp）
用法：python scripts/animate.py assets/gothic-lolita.jpg out_dir [scale=2.4] [workers=2]
      PREVIEW=120,210 python scripts/animate.py ...   -> 只渲染这几帧，输出 16 位 PNG
      原图的下半张脸会先做清理（JPEG 去块 + 以亮度为引导重建色度，见 clean_face）。
      每帧按 scale 倍原图尺寸渲染（2.4 -> 3840x2160，即 2x2 超采样），再用区域平均
      缩小到 1920x1080（抗锯齿），只在边缘处对亮度做锐化，全程保持 16 位精度，
      直到每个编码器各自只量化一次。输出为 8 秒无缝循环：
      -> out_dir/gothic-lolita.avif  1920x1080@60，AV1 10-bit 4:4:4（README 主图；全分辨率色度
                                     让红唇边缘清晰，10 位让渐变没有色带）
         out_dir/gothic-lolita.webp  1280x720@30，给不支持动态 AVIF 的浏览器回退用（sharp YUV，q88）
         out_dir/gothic-lolita.mp4   1920x1080@60，H.264 8-bit 4:2:0 BT.709，带抖动（点击打开的版本）
"""
import sys, os, subprocess, tempfile, numpy as np, cv2
from multiprocessing import Pool

SRC, OUT = sys.argv[1], sys.argv[2]
K = float(sys.argv[3]) if len(sys.argv) > 3 else 2.4
OUT_W, OUT_H = 1920, 1080              # 最终输出分辨率（1080p）
WORKERS = int(sys.argv[4]) if len(sys.argv) > 4 else 2
os.makedirs(OUT, exist_ok=True)
FPS, DUR = 60, 8.0                       # 8 秒循环：下面所有运动周期都能整除 8 秒
N = int(FPS * DUR)
TAU = 2 * np.pi

img = cv2.imread(SRC).astype(np.float32)
H, W = img.shape[:2]
gx, gy = np.meshgrid(np.arange(W, dtype=np.float32), np.arange(H, dtype=np.float32))
GRAY = cv2.cvtColor(img.astype(np.uint8), cv2.COLOR_BGR2GRAY)

# ======================= 原图清理（嘴部 / 下半张脸） =======================
# 原图 JPEG 是 4:2:0 采样：色度只有一半分辨率，并按 16x16 的块量化，所以嘴唇的红色
# 在皮肤上是一级级方块状的台阶，并不贴合画出来的唇线。每个表情都会把这些台阶一起
# 扭曲，看上去就是锯齿状、还在爬动的唇边。所以在任何变形之前从根源上修掉：先用
# 自引导滤波对亮度去块（抹平幅度很小的块状台阶，同时保留线稿），再以亮度为引导
# 重新推出色度，让红色边缘吸附到画出来的唇线上。只处理下半张脸：在其他地方
# （头发、缎带）这种联合滤波会洗掉那些饱和度高、又不是亮度线性函数的小细节。
def guided(I, p, r, eps):
    b = lambda x: cv2.boxFilter(x, -1, (2 * r + 1, 2 * r + 1))
    mI, mp = b(I), b(p)
    a = (b(I * p) - mI * mp) / (b(I * I) - mI * mI + eps)
    return b(a) * I + b(mp - a * mI)

def clean_face(src):
    ycc = cv2.cvtColor(src, cv2.COLOR_BGR2YCrCb)
    # eps 取 30：抹平嘴角 / 下颌附近的 JPEG 蚊式噪声（±3~5 个灰阶）；不处理的话，
    # 微笑变形会把它们拉成与下颌线平行的淡淡条纹
    y = guided(ycc[..., 0], ycc[..., 0], 2, 30.0)
    ycc[..., 0] = y
    k = np.ones((7, 7), np.uint8)
    for c in (1, 2):
        ch = ycc[..., c]
        # 限制在原图的局部取值范围内：联合滤波可以让红色边缘变锐利，但绝不能凭空
        # 造出附近本来没有的颜色（它在暗部会外推出离谱的值）
        ycc[..., c] = np.clip(guided(y, ch, 4, 40.0), cv2.erode(ch, k), cv2.dilate(ch, k))
    m = np.zeros(src.shape[:2], np.float32)
    cv2.ellipse(m, (652, 398), (92, 46), 8, 0, 360, 1.0, -1)          # 嘴唇 + 嘴角 + 下巴
    m = cv2.GaussianBlur(m, (0, 0), 10)[..., None]
    # 截断到 0~255：YCrCb 转回 BGR 时，饱和的红色可能溢出几个灰阶；而后面的底板会转成
    # uint8（-1 会回绕成 255，画出错误的颜色）
    return np.clip(m * cv2.cvtColor(ycc, cv2.COLOR_YCrCb2BGR) + (1 - m) * src, 0, 255)

img = clean_face(img)

def poly(pts):
    m = np.zeros((H, W), np.uint8); cv2.fillPoly(m, [np.array(pts, np.int32)], 1); return m

def soft_poly(pts, sigma):
    return cv2.GaussianBlur(poly(pts).astype(np.float32), (0, 0), sigma)

def smooth(x):
    x = np.clip(x, 0, 1); return x * x * (3 - 2 * x)

def aa(mask):                             # 硬遮罩，只保留约 1 px 的抗锯齿边缘
    m = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), 0.7); m[m < 0.04] = 0; return m

def ring(mask, out_px, in_px):            # 遮罩边缘两侧的一圈带状区域（用于修补空洞）
    m = (mask > 0.02).astype(np.uint8)
    o = cv2.dilate(m, np.ones((2 * out_px + 1,) * 2, np.uint8))
    i = cv2.erode(m, np.ones((2 * in_px + 1,) * 2, np.uint8))
    return (o & (1 - i)).astype(np.uint8)

def rot_field(ang, piv):                  # 绕 piv 旋转 ang 的位移场（目标像素 -> 源像素的偏移）
    rx, ry = gx - piv[0], gy - piv[1]
    c, s = np.cos(ang), np.sin(ang)
    return c * rx - s * ry - rx, s * rx + c * ry - ry

# ======================= 眼睛：眨眼 + 视线 =======================
# up 描的是上睫毛带的下边缘，lo 描的是下眼睑线
EYES = [
    dict(up=[(564, 289), (575, 285), (590, 285), (603, 287), (613, 292), (620, 300), (628, 311)],
         lo=[(564, 289), (572, 300), (583, 313), (598, 317), (612, 316), (620, 314), (628, 311)],
         lash=5, skin=12),
    dict(up=[(697, 329), (705, 322), (715, 318), (735, 316), (754, 317), (766, 319), (773, 322)],
         lo=[(697, 329), (710, 335), (726, 341), (741, 342), (760, 339), (773, 322)],
         lash=5, skin=12),
]

def blink_map(t):
    """闭合程度为 t 时的竖直映射（目标 -> 源）：上眼睑向下滑过眼球并把它遮住。"""
    my = gy.copy()
    if t <= 0: return my
    for e in EYES:
        ux, uy = np.array(e['up'], np.float32).T
        lx, ly = np.array(e['lo'], np.float32).T
        L, S = e['lash'], e['skin']
        for x in range(int(ux.min()), int(ux.max()) + 1):
            yu = np.interp(x, ux, uy); yl = np.interp(x, lx, ly)
            yn = yu + t * max(yl - yu - 0.5, 0)
            ytop = yu - L - S
            ys = np.arange(int(ytop), int(np.ceil(yn)) + 1, dtype=np.float32)
            src = ys.copy()
            lash = ys >= yn - L
            src[lash] = ys[lash] - (yn - yu)
            sk = (~lash) & (ys >= ytop)
            src[sk] = ytop + (ys[sk] - ytop) * (yu - L - ytop) / max(yn - L - ytop, 1e-3)
            my[ys.astype(int), x] = src
    return my

# 视线：只把上下眼睑之间的内容（虹膜 + 眼白）水平平移，越靠近眼角平移越少，
# 由眼白来吸收这段位移；眼睑和睫毛完全不动。
GAZE_W = np.zeros((H, W), np.float32)
for e in EYES:
    ux, uy = np.array(e['up'], np.float32).T
    lx, ly = np.array(e['lo'], np.float32).T
    x0, x1 = int(ux.min()), int(ux.max())
    for x in range(x0, x1 + 1):
        yu = np.interp(x, ux, uy); yl = np.interp(x, lx, ly)
        taper = smooth((x - x0) / 12.0) * smooth((x1 - x) / 12.0)
        GAZE_W[int(np.ceil(yu + 0.5)):int(yl - 0.5) + 1, x] = taper

# ======================= 嘴 / 脸颊：表情 =======================
# 嘴唇是闭合的线稿，所以每个表情都只是把已经画好的内容做一次小而平滑的变形（不重绘）。
# 在原图上描出的关键点：左嘴角 (616,390)，右嘴角 (689,404)，下唇中点 (650,409)。
# 偏移量都是"目标 -> 源"：dy = +u 表示该部位向上移动 u px。
# 所有分量叠加后的最大梯度小于 0.75 px/px，所以变形永远不会折叠。
def gbump(cx, cy, sx, sy):
    return np.exp(-(((gx - cx) / sx) ** 2 + ((gy - cy) / sy) ** 2) / 2).astype(np.float32)

MCL, MCR = gbump(616, 390, 10, 7), gbump(689, 404, 10, 7)          # 左右嘴角
LIP_LO = gbump(651, 410, 16, 5.5)                                     # 下唇主体
CHEEK_L, CHEEK_R = gbump(596, 330, 16, 9), gbump(738, 352, 20, 10)    # 下眼睑正下方的脸颊
ZERO = np.zeros((H, W), np.float32)
# 每个表情通道强度为 1 时的 (dx, dy)；幅度按 README 显示宽度（约 830 px，大约是原图的
# 一半）来定，在那个尺寸下整张嘴只有约 40 px 宽
SMILE = (2.4 * MCL - 2.6 * MCR,                                        # 嘴角向外拉宽
         4.8 * MCL + 5.2 * MCR + 0.6 * LIP_LO + 1.4 * CHEEK_L + 1.6 * CHEEK_R)
SMIRK = (-1.0 * MCR, 2.6 * MCR)                                        # 只动右嘴角
PRESS = (-1.3 * MCL + 1.3 * MCR,                                       # 嘴角向内收
         2.0 * LIP_LO + 0.6 * MCL + 0.6 * MCR)                         # 下唇向上卷
CORNER = (ZERO, 0.7 * MCL + 0.7 * MCR)                                 # 随呼吸的极小上扬
# 眉毛透过刘海露出来，是几条细线：左眉约 (563..640, 240..270)，右眉约 (700..783, 277..287)
BROW_L = gbump(602, 256, 30, 9); BROW_R = gbump(742, 282, 32, 8)
BROW = (ZERO, 4.5 * BROW_L + 4.2 * BROW_R)                             # 双眉上挑（刘海是竖直走向的，所以发丝几乎不会被弯折）
ARCH = (ZERO, 3.2 * BROW_R)                                            # 右眉挑起
# 脸颊上淡淡的腮红（只改颜色，按 BGR 通道相乘），作用在头部图层上
BLUSH = np.clip(gbump(588, 352, 24, 16) + gbump(748, 376, 28, 17), 0, 1)
BLUSH_TINT = np.array([0.93, 0.90, 1.05], np.float32)

def env(t, a, b, rise, fall):
    """0 -> 1 -> 0 的包络：在 [a, a+rise] 内缓入，在 [b-fall, b] 内缓出。"""
    if t <= a or t >= b: return 0.0
    return smoother((t - a) / rise) * (1 - smoother((t - (b - fall)) / fall))

def smoother(x):                          # C2 缓动：两端的速度和加速度都为 0，
    x = min(max(x, 0.0), 1.0)             # 所以嘴唇起动和停下时都不会有可见的顿挫
    return x * x * x * (x * (6 * x - 15) + 10)

def expression(t):
    """表情时间轴。所有通道在 t = 0 和 t = 8 s 时都为 0，保证循环无缝。
    1.0 s  快速挑眉（"哦，嗨"）；1.2 s 微笑逐渐出现（眼睛眯起，淡淡腮红）；
    2.45 s 加深成一侧嘴角上扬的坏笑，挑起一侧眉毛，在视线瞥开的同时俏皮地歪头；
    5.0 s  表情消退；5.35 s 短暂抿嘴（"嗯"）并轻轻点头。"""
    return dict(flash=env(t, 1.0, 1.65, 0.15, 0.35), smile=env(t, 1.2, 5.3, 0.7, 0.8),
                smirk=env(t, 2.45, 4.5, 0.35, 0.5), press=env(t, 5.35, 6.0, 0.18, 0.3),
                nod=env(t, 5.3, 6.15, 0.3, 0.45))

def face_field(t, b):
    e = expression(t)
    w = ((SMILE, e['smile']), (SMIRK, e['smirk']), (PRESS, e['press']), (CORNER, b),
         (BROW, e['flash']), (ARCH, e['smirk']))
    return sum(f[0] * k for f, k in w), sum(f[1] * k for f, k in w)

# ======================= 头部（含手）：刚体，在下颌处硬切 =======================
HEAD_POLY = [(395, 60), (470, 42), (560, 40), (700, 40), (830, 44), (950, 58), (1022, 140),
             (1035, 260), (1015, 360), (960, 388), (905, 372), (880, 345), (840, 330),
             (800, 350), (790, 375), (757, 418), (720, 431), (680, 440), (660, 447), (642, 446),
             (640, 470), (636, 490), (600, 472), (560, 452), (530, 440), (522, 352),
             (420, 325), (388, 200)]
HAND_POLY = [(488, 212), (562, 212), (566, 300), (592, 330), (622, 380), (646, 445), (642, 496),
             (600, 474), (560, 454), (528, 442), (498, 422), (482, 340)]
_hh = poly(HEAD_POLY) | poly(HAND_POLY)
HEADHARD = _hh.astype(np.float32)
# HEAD = 头部图层上的每个像素跟随头部刚体运动的比例（头部多边形内部为 1）。
# 头部图层在头部多边形外面带着的所有东西，都必须在足够长的距离上跟随，才能保持刚体感。
# 以前只用 45 px 的衰减带，整段头部位移（约 5 px）被挤进这条窄带，导致每次歪头时
# 垂下的鬓发被拉伸约 30%，手腕被拉伸约 12%。
ARM_ZONE = poly([(470, 430), (530, 440), (560, 452), (600, 472), (636, 490), (645, 600), (470, 600)])
STRAND_ZONE = poly([(790, 375), (800, 350), (840, 330), (875, 345), (880, 440), (780, 440)])
PIV = (600.0, 465.0)                      # 下巴托在手上的支点
_follow = lambda m, r: smooth(1 - cv2.distanceTransform(1 - m, cv2.DIST_L2, 5) / r)
# 前臂：从画面下方的手肘处弯折，跟随比例沿前臂线性衰减
# （手腕 y≈470 -> 区域底边 y=600），也就是手臂像杠杆一样摆动，而不是像橡皮筋一样被拉长
_arm_col = cv2.dilate(ARM_ZONE, np.ones((41, 41), np.uint8))
_d_hand = cv2.distanceTransform(1 - _hh, cv2.DIST_L2, 5)        # 在手 / 下颌上为 0
_d_cut = np.maximum(600 - gy, 0)                                  # 在该区域与身体交界处为 0
_arm_w = smooth(_d_cut / (_d_hand + _d_cut + 1e-3))              # 手腕处为 1 -> y=600 处为 0
# 鬓发从头上垂下来：完全跟随头部（再叠加它自己的摆动，见 hair_field）
_strand = cv2.dilate(STRAND_ZONE, np.ones((11, 11), np.uint8))
HEAD = np.maximum.reduce([_follow(_hh, 45.0), _follow(_strand, 30.0),
                          _arm_col * _arm_w]).astype(np.float32)

BRAID_L = soft_poly([(525, 55), (565, 105), (550, 200), (535, 300), (485, 330), (415, 300),
                     (398, 200), (415, 95), (465, 50)], 14)
BRAID_R = soft_poly([(835, 55), (945, 65), (1005, 150), (1020, 255), (1005, 340), (960, 370),
                     (895, 335), (865, 245), (845, 150)], 14)
STRAND_R = soft_poly([(805, 270), (850, 270), (865, 440), (812, 440)], 6)
BANGS = soft_poly([(575, 110), (790, 110), (800, 270), (575, 260)], 12)
_hd = np.clip(cv2.distanceTransform(1 - poly(HAND_POLY), cv2.DIST_L2, 5) / 25.0, 0, 1)
HAND_FREE = smooth(_hd).astype(np.float32)                 # 手指上不叠加头发的运动

# 点头 = 脸以下巴为支点向前俯。平面画面里没有真正的俯仰；以前的做法是把头部图层
# 竖直缩放，会把整个轮廓（头顶、发辫、耳朵）一起压扁，看起来就像头变扁再弹回。
# 现在轮廓保持刚体，只让脸的内部向下滑（头骨正面比轮廓移动得更远：视差），
# 离下巴越高滑得越多，并且越靠近被手托着的那侧脸颊越弱。
FACE_IN = soft_poly([(560, 232), (805, 236), (812, 330), (785, 418), (705, 442), (640, 440),
                     (566, 372)], 14)
NOD_PAR = (FACE_IN * np.clip((PIV[1] - gy) / 180.0, 0, 1) * smooth((gx - 555) / 110.0)
           * HAND_FREE).astype(np.float32)

def hair_field(t):
    """头发 = 缓慢、沉重、彼此叠加的几列波（周期 8/3 s、2 s、1.6 s），相位沿着发丝方向
    和横跨发丝方向都在变化，所以相邻的发丝不会整齐划一地同步摆动。"""
    w1, w2, w3 = TAU * t / (8 / 3), TAU * t / 2.0, TAU * t / 1.6
    dx = np.zeros((H, W), np.float32); dy = np.zeros((H, W), np.float32)
    # 麻花辫绕扎发点摆动：每个点转过一个角度（越靠近辫梢角度越大，相位沿发辫向下传播，
    # 于是发辫会弯曲），所以它到扎发点的距离始终不变。以前的水平推移会让向侧面绕圈的
    # 发辫每个周期被拉长、缩短 5~12%，看起来像橡皮筋。辫梢处的摆幅与原来一致。
    def swing(cx, cy, theta):             # 绕 (cx, cy) 逐像素旋转的位移场（目标 -> 源）
        rx, ry = gx - cx, gy - cy; c, s = np.cos(theta), np.sin(theta)
        return c * rx - s * ry - rx, s * rx + c * ry - ry
    d = np.hypot(gx - 540, gy - 85); a = np.clip((d - 25) / 230, 0, 1)
    th = a * (7.5 * np.sin(w1 - d / 140) + 2.5 * np.sin(w2 - d / 55 + 0.7)
              + 1.0 * np.sin(w3 - d / 60)) / 240.0
    sx, sy = swing(540, 85, th); dx += BRAID_L * sx; dy += BRAID_L * sy
    d = np.hypot(gx - 860, gy - 85); a = np.clip((d - 25) / 260, 0, 1)
    th = a * (8.0 * np.sin(w1 - d / 150 + 0.9) + 2.5 * np.sin(w2 - d / 55 + 2.1)
              + 1.0 * np.sin(w3 - d / 60 + 1.0)) / 260.0
    sx, sy = swing(860, 85, th); dx += BRAID_R * sx; dy += BRAID_R * sy
    a = np.clip((gy - 270) / 160, 0, 1)
    dx += STRAND_R * a * (4.5 * np.sin(w1 - gy / 90 + 0.3) + 1.5 * np.sin(w2 - gy / 40))
    a = np.clip((gy - 110) / 160, 0, 1) * np.clip((285 - gy) / 25, 0, 1)
    dx += BANGS * a * (1.4 * np.sin(w2 - gy / 80 + gx / 24 + 2.0) + 0.6 * np.sin(w3 - gx / 16 + gy / 50))
    return dx * HAND_FREE, dy * HAND_FREE

# ======================= 遮罩 / 透明度 =======================
def cached_mask(suffix, model):
    p = os.path.splitext(SRC)[0] + suffix
    if not os.path.exists(p):
        from rembg import new_session, remove
        from PIL import Image
        remove(Image.open(SRC).convert("RGB"), session=new_session(model), only_mask=True).save(p)
    return cv2.imread(p, 0).astype(np.float32) / 255.0

# --- 头部图层透明度（动漫抠图模型，发辫部分再沿线稿重新切一遍） ---
A = smooth((cached_mask("-mask.png", "isnet-anime") - 0.30) / 0.15)
cv2.rectangle(A, (370, 340), (905, 620), 1.0, -1)
_ink = cv2.morphologyEx((GRAY < 125).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
_ink = cv2.dilate(_ink, np.ones((3, 3), np.uint8)).astype(np.float32)
_zone = (poly([(525, 55), (565, 105), (550, 200), (535, 300), (485, 330), (415, 300), (398, 200), (415, 95), (465, 50)])
         | poly([(835, 55), (945, 65), (1005, 150), (1020, 255), (1005, 340), (960, 370), (895, 335), (865, 245), (845, 150)]))
_zone = (cv2.dilate(_zone, np.ones((25, 25), np.uint8)) > 0) & (gy < 340)
_near = cv2.dilate((A > 0.5).astype(np.uint8), np.ones((29, 29), np.uint8)).astype(np.float32)
A[_zone] = (_ink * _near)[_zone]
A = np.maximum(A, cv2.dilate(A, np.ones((3, 3), np.uint8)))
_inkS = ((GRAY < 110).astype(np.float32) * STRAND_ZONE) * (A > 0.5)
A_HEAD = aa(np.maximum(A * np.maximum(HEADHARD, ARM_ZONE), _inkS) > 0.5)

# --- 身体图层透明度：手工描的轮廓，边缘再用通用抠图模型细化 ---
BODY_OUT = poly([(372, 410), (392, 368), (430, 345), (480, 335), (540, 330), (900, 330), (960, 345),
                 (1010, 360), (1045, 400), (1070, 460), (1090, 510), (1150, 490), (1220, 485),
                 (1262, 500), (1265, 560), (1340, 575), (1400, 595), (1445, 600), (1462, 638),
                 (1520, 650), (1556, 640), (1556, 858), (445, 858), (442, 780), (446, 720),
                 (420, 690), (385, 645), (368, 570), (366, 480)])
_core = cv2.erode(BODY_OUT, np.ones((29, 29), np.uint8))
_gen = (cached_mask("-mask-body.png", "isnet-general-use") > 0.3).astype(np.uint8)
_body = (_core | (BODY_OUT & _gen)) & (1 - _hh)
# 下颌 / 手掌 / 辫梢下面，身体其实一直延伸到头的后面：头抬起时，那里露出来的应该是
# 身体（衣领、袖口、肩部荷叶边），而不是背景
NECK = _hh & cv2.dilate(_body, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (45, 45)))
A_BODY = aa(_body | NECK)

# --- 蕾丝裙：只取浅色蕾丝（深藏青色的布料不动），并限制在荷叶边线下方的区域内
LACE_ZONE = poly([(1085, 560), (1150, 498), (1215, 483), (1255, 494), (1262, 555), (1300, 565),
                  (1340, 573), (1400, 592), (1442, 595), (1460, 635), (1500, 645), (1550, 635),
                  (1550, 700), (1495, 725), (1420, 735), (1415, 848), (1090, 848), (1080, 640)])
# 浅色蕾丝，内部阴影用 15 px 闭运算填满，让每层荷叶边作为一个整体移动；只有大块的
# 深色区域（藏青布料、背景）被排除在外。画框装饰也不包括在内。
_lace = cv2.morphologyEx((GRAY > 120).astype(np.uint8), cv2.MORPH_CLOSE,
                         cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
_lace = cv2.morphologyEx(_lace, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8)) & LACE_ZONE
A_LACE = aa(_lace)
LACE_W = smooth((gx - 1090) / 110.0)          # 左侧与身体相连（不动）

# --- 饰品 ---
PEND_PIV = (705.0, 452.0)                     # 宝石链挂在领口胸针上
A_PEND = aa(poly([(660, 446), (668, 520), (681, 580), (693, 640), (700, 660), (730, 670),
                  (766, 662), (769, 640), (759, 580), (749, 520), (740, 480), (728, 446)]))
RIBBONS = [  # (区域, 支点 = 蝴蝶结的结, 基础摆幅（度）, 相位)
    (poly([(728, 658), (748, 658), (762, 690), (782, 745), (778, 762), (755, 762), (735, 710), (726, 680)]),
     (737.0, 664.0), 1.4, 0.3),
    (poly([(914, 734), (940, 734), (948, 742), (962, 768), (988, 800), (962, 815), (940, 806), (925, 776),
           (912, 748)]),                    # 避开红色的袖口边
     (930.0, 732.0), 1.8, 1.9),
]
RIB_ALPHA = [aa(cv2.dilate(((GRAY < 60) & (z > 0)).astype(np.uint8), np.ones((3, 3), np.uint8)) & z)
             for z, _, _, _ in RIBBONS]
A_ACC = np.clip(A_PEND + sum(RIB_ALPHA), 0, 1)

# --- 身体微动的权重 ---
BREATH_W = (np.exp(-((gx - 720) / 420) ** 2) * smooth((800 - gy) / 300.0)).astype(np.float32)
RCUFF = soft_poly([(835, 672), (1002, 672), (1008, 808), (832, 808)], 14)
# 布料挂在一条固定线上，只有自由边缘在摆动：权重 = 到这条线的距离
CUFF_EDGE = smooth(np.abs(gy - (715 + (gx - 840) * 0.125)) / 60.0)   # 腕带约在 y715..735
FRILL_EDGE = smooth((gy - 752) / 70.0)                               # 袖边荷叶边向下垂
LACE_EDGE = smooth((860 - gy) / 250.0)                               # 荷叶边的上缘是自由的
FRILL = soft_poly([(600, 752), (1000, 752), (1000, 850), (600, 850)], 10) * smooth((852 - gy) / 12)

# ======================= 底板（用修补好的内容填充露出的细缝） =======================
u8 = img.astype(np.uint8)
_allA = np.maximum.reduce([A_HEAD, A_BODY, A_LACE])
# 填充整个角色所占的区域（而不只是边缘的一圈）：如果只修补一圈，inpaint 也会采样到
# 角色自己的内部，摆动的发辫露出来的就是深色发色的污迹，而不是浅色背景。
# 反正只有移动的边缘露出来的部分才会被看到。
BG_PLATE = cv2.inpaint(u8, cv2.dilate((_allA > 0.02).astype(np.uint8), np.ones((9, 9), np.uint8)) * 255,
                       5, cv2.INPAINT_TELEA).astype(np.float32)
# 头后面的身体：同样用周围的身体内容填满头部所占的整个区域
_bh = cv2.dilate((A_HEAD > 0.02).astype(np.uint8), np.ones((9, 9), np.uint8)) \
      | cv2.dilate(NECK, np.ones((9, 9), np.uint8)) \
      | cv2.dilate((A_ACC > 0.02).astype(np.uint8), np.ones((7, 7), np.uint8)) | ring(A_LACE, 4, 14)
BODY_SRC = cv2.inpaint(u8, _bh * 255, 5, cv2.INPAINT_TELEA).astype(np.float32)

# ======================= 笼中鸟（背景里唯一的活物） =======================
# 图层顺序：去掉鸟的笼内背景 -> 鸟（栏杆处已补全）-> 原图的栏杆 / 栖木（永远不动）。
# 坐标取自原图 x∈[1400,1600]、y∈[200,400] 放大 6 倍后的描点。
_bp = lambda pts: [(1400 + x / 6.0, 200 + y / 6.0) for x, y in pts]
BIRD_POLY = _bp([(420,362),(452,335),(475,290),(520,248),(575,240),(628,262),(668,310),(700,385),
                 (745,420),(850,470),(930,560),(985,620),(992,760),(1000,880),(960,880),(900,850),
                 (830,862),(790,845),(765,850),(800,860),(745,950),(700,955),(668,945),(725,870),
                 (712,820),(655,770),(590,700),(540,620),(510,540),(510,470),(490,420),(455,385),(425,385)])
BIRD_BARS = [_bp(b) for b in ([(455,-20),(345,960)], [(690,-20),(563,1000)], [(920,40),(818,1030)],
                              [(932,-20),(930,1100)], [(995,-20),(1005,1100)], [(0,915),(1000,1010)])]
BX0, BY0, BX1, BY1 = 1440, 210, 1590, 385           # 只在这个小窗口里计算
_q = 4                                              # 在 4 倍尺寸上画线再缩小 = 抗锯齿
_bars = np.zeros((H * _q, W * _q), np.uint8)
for a, b_ in BIRD_BARS:
    cv2.line(_bars, tuple(int(v * _q) for v in a), tuple(int(v * _q) for v in b_), 255, int(4.6 * _q))
BARS_A = cv2.resize(_bars, (W, H), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
_bird = poly(BIRD_POLY)
A_BIRD = aa(cv2.dilate(_bird, np.ones((3, 3), np.uint8)))
_barsB = (cv2.dilate((BARS_A > 0.05).astype(np.uint8), np.ones((3, 3), np.uint8)))
_u = np.clip(img, 0, 255).astype(np.uint8)
BIRD_SRC = cv2.inpaint(_u, (_barsB & cv2.dilate(_bird, np.ones((9, 9), np.uint8))) * 255, 4,
                       cv2.INPAINT_TELEA).astype(np.float32)
BIRD_BG = cv2.inpaint(_u, (cv2.dilate(_bird, np.ones((7, 7), np.uint8)) | _barsB) * 255, 6,
                      cv2.INPAINT_TELEA).astype(np.float32)
# 眼皮：用眼睛外圈的羽毛颜色盖住眼珠
EYE_C = (1400 + 550 / 6.0, 200 + 322 / 6.0)
_eye = np.zeros((H, W), np.uint8)
cv2.ellipse(_eye, (int(round(EYE_C[0])), int(round(EYE_C[1]))), (5, 4), 0, 0, 360, 1, -1)
BIRD_LID = cv2.inpaint(np.clip(BIRD_SRC, 0, 255).astype(np.uint8), _eye * 255, 3,
                       cv2.INPAINT_TELEA).astype(np.float32)

def bird_motion(t):
    """8 秒无缝循环：呼吸 → 歪头张望 → 小跳一下 → 抖尾 → 啄两下。"""
    return dict(
        tilt=env(t, 0.5, 2.3, 0.14, 0.18) - 0.8 * env(t, 2.5, 3.4, 0.12, 0.16) + 0.7 * env(t, 4.9, 5.7, 0.12, 0.16),
        hop=max(0.0, np.sin(np.pi * (t - 3.65) / 0.34)) if 3.65 < t < 3.99 else 0.0,
        tail=(env(t, 4.05, 4.3, 0.09, 0.12) + env(t, 4.33, 4.6, 0.09, 0.14)),
        peck=env(t, 6.1, 6.55, 0.2, 0.2) + env(t, 6.65, 7.15, 0.2, 0.25),
        blink=max(env(t, a, a + 0.18, 0.07, 0.07) for a in (1.5, 5.3, 7.55)),
        breath=0.5 - 0.5 * np.cos(TAU * t / 1.0))

def bird_layer(out, t):
    """把鸟画进高分辨率画面 out（原地修改 ROI）。"""
    m = bird_motion(t)
    x = gx[BY0:BY1, BX0:BX1]; y = gy[BY0:BY1, BX0:BX1]
    sx, sy = x.copy(), y.copy()                     # 目标 -> 源，依次叠加各个关节
    def rot(px, py, ang):
        rx, ry = sx - px, sy - py; c, s = np.cos(ang), np.sin(ang)
        return px + c * rx - s * ry, py + s * rx + c * ry
    feet = (1515.0, 350.0)
    sy = sy + 6.0 * m['hop']                        # 小跳：整只鸟离开栖木
    grip = smooth((348 - y) / 30.0)                 # 脚爪抓住栖木，啄食时不动
    sx, sy = rot(*feet, np.deg2rad(8.0 * m['peck']) * grip)
    head = smooth((286 - y) / 24.0) * smooth((1548 - x) / 24.0)
    sx, sy = rot(1512.0, 272.0, np.deg2rad(12.0 * m['tilt'] + 6.0 * m['peck']) * head)
    tail = smooth((x - 1532) / 26.0)
    sx, sy = rot(1532.0, 312.0, np.deg2rad(9.0 * m['tail']) * tail)
    chest = np.exp(-(((x - 1515) / 26.0) ** 2 + ((y - 300) / 28.0) ** 2))
    sx = sx + chest * 1.3 * m['breath']; sy = sy + chest * 0.5 * m['breath']
    # 升到高分辨率
    X0, Y0, X1, Y1 = [int(round(v * K)) for v in (BX0, BY0, BX1, BY1)]
    size = (X1 - X0, Y1 - Y0)
    hi = lambda f: cv2.resize(f.astype(np.float32), size, interpolation=cv2.INTER_CUBIC)
    MX = gx2[Y0:Y1, X0:X1] + hi(sx - x) * K; MY = gy2[Y0:Y1, X0:X1] + hi(sy - y) * K
    src = bigBird if m['blink'] <= 0 else bigBird + bigEye * m['blink'] * (bigLid - bigBird)
    c = cv2.remap(src, MX, MY, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
    a = cv2.remap(bigBirdA, MX, MY, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)[..., None]
    a = a * smooth((1565.0 * K - gx2[Y0:Y1, X0:X1]) / (3.0 * K))[..., None]   # 尾巴不越过笼子右缘 / 画框
    roi = a * c + (1 - a) * bigBirdBG[Y0:Y1, X0:X1]
    bar = bigBars[Y0:Y1, X0:X1]
    out[Y0:Y1, X0:X1] = bar * big[Y0:Y1, X0:X1] + (1 - bar) * roi

# ======================= 时间轴 =======================
def breath(t):                            # 4 秒一个周期：40% 吸气，60% 呼气，带缓动
    p = (t % 4.0) / 4.0
    return 0.5 - 0.5 * np.cos(np.pi * p / 0.4) if p < 0.4 else 0.5 + 0.5 * np.cos(np.pi * (p - 0.4) / 0.6)

BLINKS = [0.8, 4.45, 6.85, 7.2]           # 最后两个 = 连续眨两次眼
def blink_curve(t):
    c = 0.0
    for b in BLINKS:
        u = t - b
        if u < 0: continue
        if u < 0.07:   v = u / 0.07
        elif u < 0.11: v = 1.0
        elif u < 0.26: v = 1 - (u - 0.11) / 0.15
        else: continue
        c = max(c, smooth(v))
    return c

GLANCES = [(2.4, 4.2, 2.4), (5.9, 6.6, -0.9)]   # (开始, 结束, 平移 px)：每次眼球跳动用时 0.12 s
def gaze(t):
    g = 0.0
    for a, b, amp in GLANCES:
        if a <= t < b: g += amp * smooth((t - a) / 0.12) * (1 - smooth((t - (b - 0.12)) / 0.12))
    return g

# ======================= 高分辨率缓冲区 =======================
W2, H2 = int(round(W * K)), int(round(H * K))
R = lambda a, it=cv2.INTER_LANCZOS4: cv2.resize(a, (W2, H2), interpolation=it)
big = R(img); bigPlate = R(BG_PLATE)
# 身体图层的源图 = 原图，但上层（头部 / 蕾丝 / 饰品）原本所在的位置改用修补后的身体底板
_up = R(np.maximum.reduce([A_HEAD, A_LACE, A_ACC]), cv2.INTER_LINEAR)[..., None]
bigBody = _up * R(BODY_SRC) + (1 - _up) * big
bA = {n: R(a, cv2.INTER_LINEAR)[..., None] for n, a in
      dict(head=A_HEAD, body=A_BODY, lace=A_LACE, acc=A_ACC).items()}
_au = R(_allA, cv2.INTER_LINEAR)[..., None]
bigBG = _au * bigPlate + (1 - _au) * big   # 静态图层：原图，只有角色下面换成背景底板
gx2, gy2 = np.meshgrid(np.arange(W2, dtype=np.float32), np.arange(H2, dtype=np.float32))
bigBlush = R(BLUSH, cv2.INTER_LINEAR)
bigBird, bigLid, bigBirdBG = R(BIRD_SRC), R(BIRD_LID), R(BIRD_BG)
bigBirdA = R(A_BIRD, cv2.INTER_LINEAR)
bigBars = R(BARS_A, cv2.INTER_LINEAR)[..., None]
bigEye = R(cv2.GaussianBlur(_eye.astype(np.float32), (0, 0), 0.8), cv2.INTER_LINEAR)[..., None]
# 位移场用双三次插值放大：双线性插值出来的位移场在每个源像素处都有折角，会把变形后
# 的细线（唇线、睫毛线）弯成一段段的小折线
up = lambda f: cv2.resize(f.astype(np.float32), (W2, H2), interpolation=cv2.INTER_CUBIC)

def warp(src, alpha, dx, dy):
    MX = up(dx) * K + gx2; MY = up(dy) * K + gy2
    c = cv2.remap(src, MX, MY, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
    a = cv2.remap(alpha, MX, MY, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)[..., None]
    return c, a

def frame(i):
    t = i / FPS
    b = breath(t)
    # ---- 身体：呼吸起伏（胸口 2.6 px，肩膀约 1.5 px）+ 袖口 / 荷叶边的飘动（布料）
    bdy = 2.6 * b * BREATH_W
    # 布料按整块移动（不要短波长的波纹，那看起来像热浪扭曲）：一阵缓慢的风带来的摆动，
    # 相位只在很长的距离上才有延迟，越靠近自由边缘摆得越多。
    ph = (gx - 840) / 400.0
    sway = 1.4 * np.sin(TAU * t / 2.0 + 0.4 - ph) + 0.4 * np.sin(TAU * t / (4 / 3) + 1.1 - ph)
    lift = 0.6 * np.sin(TAU * t / 2.0 + 1.6 - ph)
    fdx = RCUFF * CUFF_EDGE * sway + FRILL * FRILL_EDGE * 0.6 * sway
    fdy = RCUFF * CUFF_EDGE * lift + FRILL * FRILL_EDGE * 0.4 * lift
    body_dx, body_dy = fdx, bdy + fdy
    # ---- 蕾丝裙：每层荷叶边整体摆动；一阵风从左向右传过约 2000 px
    lp = (gx - 1090) / 350.0 + gy / 400.0
    lw = LACE_W * LACE_EDGE
    lace_dx = lw * (1.6 * np.sin(TAU * t / (8 / 3) - lp) + 0.5 * np.sin(TAU * t / 1.6 - 1.3 * lp + 0.9))
    lace_dy = lw * 0.8 * np.sin(TAU * t / (8 / 3) - lp + 1.3)
    # ---- 饰品：跟着胸口起伏，再叠加各自的单摆运动
    acc_dx = np.zeros((H, W), np.float32); acc_dy = bdy.copy()
    pa = np.deg2rad(0.55 * np.sin(TAU * t / 2.0 - 0.9) + 0.25 * np.sin(TAU * t / 4.0 - 2.0))  # 金属链
    rx, ry = rot_field(pa, PEND_PIV)
    acc_dx += A_PEND * rx; acc_dy += A_PEND * ry
    for (z, piv, amp, ph), ra in zip(RIBBONS, RIB_ALPHA):
        r = np.hypot(gx - piv[0], gy - piv[1])
        ang = np.deg2rad(amp * np.sin(TAU * t / 1.6 + ph) + 0.4 * amp * np.sin(TAU * t / 1.0 + ph * 2))
        ang = ang * (0.6 + 0.4 * np.clip(r / 80, 0, 1.5))          # 布料越到末端弯得越多
        rx_ = gx - piv[0]; ry_ = gy - piv[1]
        sx = np.cos(ang) * rx_ - np.sin(ang) * ry_ - rx_; sy = np.sin(ang) * rx_ + np.cos(ang) * ry_ - ry_
        zz = cv2.dilate(z, np.ones((9, 9), np.uint8)).astype(np.float32)
        acc_dx += zz * sx; acc_dy += zz * sy
    # ---- 头部：在呼吸之上叠加刚体微倾（8 秒周期），再加上头发
    s = 0.5 - 0.5 * np.cos(TAU * t / 8.0)
    ex = expression(t)
    lift, ang = 2.5 * s, np.deg2rad(0.9 * s + 0.6 * ex['smirk'])     # 坏笑时再俏皮地多歪一点
    hx, hy = rot_field(ang, PIV); hy = hy + lift
    # 点头：整个头（连同托着下巴的手）刚体下沉 1 px，脸的内部再额外下滑最多 2.6 px
    # （NOD_PAR），轮廓高度始终不变。dy < 0 表示向下移动
    hy = hy - ex['nod'] * (1.0 + 2.6 * NOD_PAR)
    hb = 2.6 * b * float(BREATH_W[450, 705])                       # 脖子处传上来的呼吸起伏
    hdx, hdy = hair_field(t)
    head_dx = HEAD * hx + hdx
    head_dy = HEAD * (hy + hb) + (1 - HEAD) * bdy + hdy
    # 眼睛在源图坐标里处理：先视线（水平，只动眼睑之间），再眨眼（竖直）
    mx = gx + head_dx; my = gy + head_dy
    myA = my.copy()
    # 表情：在头部变形后的源坐标处取值，这样它会跟着头一起移动
    fdx_, fdy_ = face_field(t, b)
    m32x, m32y = mx.astype(np.float32), my.astype(np.float32)
    mx = mx + cv2.remap(fdx_, m32x, m32y, cv2.INTER_LINEAR)
    my = my + cv2.remap(fdy_, m32x, m32y, cv2.INTER_LINEAR)
    g = gaze(t)
    if g != 0:
        mx = mx - g * cv2.remap(GAZE_W, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR)
    bc = max(blink_curve(t), 0.2 * ex['smile'])                    # 微笑时眼睛会眯起
    if bc > 0:
        my = cv2.remap(blink_map(bc), mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR)
    # ---- 从后往前合成
    out = bigBG.copy()
    bird_layer(out, t)
    for src, al, dx, dy in ((bigBody, bA['body'], body_dx, body_dy),
                            (big, bA['lace'], lace_dx, lace_dy),
                            (big, bA['acc'], acc_dx, acc_dy)):
        c, a = warp(src, al, dx, dy)
        out = a * c + (1 - a) * out
    MX = up(mx - gx) * K + gx2; MY = up(my - gy) * K + gy2; MYA = up(myA - gy) * K + gy2
    c = cv2.remap(big, MX, MY, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
    if ex['smile'] > 0:                                             # 淡淡的腮红跟着脸一起动
        bl = cv2.remap(bigBlush, MX, MY, cv2.INTER_LINEAR)[..., None] * (0.55 * ex['smile'])
        c = c * (1 + bl * (BLUSH_TINT - 1))
    a = cv2.remap(bA['head'], MX, MYA, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)[..., None]
    out = a * c + (1 - a) * out
    return finish(out)

SHARP = ((0.8, 1.05), (2.0, 0.35))       # (sigma, 强度)：细边缘的锐利度 + 中等尺度的力度
def finish(out):
    """超采样帧 -> 1080p，返回 16 位 BGR（管线内部不做 8 位取整；各编码器只量化一次，
    AVIF 用 10 位，所以平滑的肤色 / 腮红渐变不会出现色带）。
    1. 区域平均缩小 = 对每条变形后的边缘做盒式平均抗锯齿；
    2. 只对亮度做双尺度 USM 锐化（锐化色度会在线稿上产生彩色光晕），并按边缘强度
       设门限，平坦的渐变永远不会被增强（正是这种增强把看不见的 1 级台阶变成可见的
       色带），结果再限制在 3x3 邻域的取值范围内（不产生光晕）。"""
    small = cv2.resize(np.clip(out, 0, 255).astype(np.float32), (OUT_W, OUT_H), interpolation=cv2.INTER_AREA)
    ycc = cv2.cvtColor(small, cv2.COLOR_BGR2YCrCb)
    y = ycc[..., 0].copy()
    det = sum(a * (y - cv2.GaussianBlur(y, (0, 0), s)) for s, a in SHARP)
    yb = cv2.GaussianBlur(y, (0, 0), 1.0)
    g = cv2.magnitude(cv2.Sobel(yb, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(yb, cv2.CV_32F, 0, 1, ksize=3)) / 8
    gate = smooth((g - 0.6) / 2.4)
    k = np.ones((3, 3), np.uint8)
    ycc[..., 0] = np.clip(y + gate * det, cv2.erode(y, k), cv2.dilate(y, k))
    bgr = np.clip(cv2.cvtColor(ycc, cv2.COLOR_YCrCb2BGR), 0, 255)
    return np.round(bgr * 257.0).astype(np.uint16)

if __name__ == "__main__":
    SNAP = {int(x) for x in os.environ.get("SNAP", "").split(",") if x}
    PREVIEW = [int(x) for x in os.environ.get("PREVIEW", "").split(",") if x]
    if PREVIEW:                           # PREVIEW=150,240 -> 只输出这几帧，存为 16 位 PNG
        with Pool(WORKERS) as pool:
            for i, fr in zip(PREVIEW, pool.imap(frame, PREVIEW)):
                cv2.imwrite(os.path.join(OUT, f"preview{i:03d}.png"), fr)
        sys.exit(0)
    # 帧以 16 位 BGR 送进来，每路输出只由 zimg 转换一次：BT.709 矩阵、有限范围、
    # Lanczos 色度重采样、有序抖动（静态的，所以帧与帧之间不会出现爬动的噪点）
    raw = ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr48le",
           "-s", f"{OUT_W}x{OUT_H}", "-r", str(FPS), "-i", "-"]
    tags = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
    z = "zscale=f=lanczos:min=gbr:pin=709:tin=709:rin=full:m=709:p=709:t=709:r=limited:d=ordered,format="
    enc = [  # 所有输出的帧节奏都恒定（60，或正好一半 30）：没有抖动，不丢帧
        # MP4：8 位 4:2:0，保证到处都能播放；aq-mode 3 把码率偏向平坦 / 暗部区域
        # （色带最容易出现的地方），降低去块强度，避免细线稿被抹糊。
        # 每个循环只有一个关键帧，关闭场景切换检测，I/P/B 帧质量一致（ipratio = pbratio = 1）：
        # x264 默认会周期性插入质量更高的关键帧（这里在第 250 帧和循环接缝处），
        # 让整幅画面明显"跳"一下，看起来像画面撕裂。
        raw + ["-vf", z + "yuv420p", "-c:v", "libx264", "-preset", "slow", "-crf", "11", "-profile:v", "high",
               "-x264-params", "aq-mode=3:aq-strength=0.9:deblock=-1,-1:keyint=480:min-keyint=480:"
                               "scenecut=0:ipratio=1.0:pbratio=1.0",
               *tags, "-movflags", "+faststart", "-tag:v", "avc1", os.path.join(OUT, "gothic-lolita.mp4")],
        # AVIF（README 主图）：10 位 4:4:4 AV1 —— 全分辨率色度让红唇清晰，色阶比 8 位
        # 细 4 倍，渐变保持平滑
        raw + ["-vf", z + "yuv444p10le", "-c:v", "libaom-av1", "-crf", "22", "-b:v", "0", "-cpu-used", "5",
               "-row-mt", "1", "-tiles", "2x2", "-g", "480", "-aom-params", "enable-keyframe-filtering=0", *tags, "-loop", "0",
               os.path.join(OUT, "gothic-lolita.avif")],
    ]
    procs = [subprocess.Popen(e, stdin=subprocess.PIPE) for e in enc]
    # WebP 回退不走 ffmpeg 的 libwebp_anim：它的 RGB→4:2:0 转换加上帧间局部更新，会在红唇
    # 这类小面积高饱和区域留下方块状色块。改为逐帧写 PNG，再用 img2webp -sharp_yuv 合成。
    tmp = tempfile.TemporaryDirectory(); names = []
    with Pool(WORKERS) as pool:
        for i, fr in enumerate(pool.imap(frame, range(N), chunksize=4)):
            if i % 2 == 0:                                  # 30 fps
                small = cv2.resize(fr, (1280, 720), interpolation=cv2.INTER_AREA)
                names.append(f"{len(names):03d}.png")
                cv2.imwrite(os.path.join(tmp.name, names[-1]), np.round(small / 257.0).astype(np.uint8))
            for pr in procs: pr.stdin.write(fr.tobytes())
            if i in SNAP: cv2.imwrite(os.path.join(OUT, f"snap{i:03d}.png"), fr)
            if i % 60 == 0: print("frame", i, flush=True)
    for pr in procs:
        pr.stdin.close()
        if pr.wait(): sys.exit("ffmpeg failed")
    cmd = ["img2webp", "-loop", "0", "-sharp_yuv"]
    for i, n in enumerate(names):                           # 33/33/34 ms：总时长恰好 8 秒
        cmd += ["-d", "34" if i % 3 == 2 else "33", "-lossy", "-q", "88", "-m", "4", n]
    subprocess.run(cmd + ["-o", os.path.abspath(os.path.join(OUT, "gothic-lolita.webp"))], cwd=tmp.name, check=True)
    tmp.cleanup()
    print("done", N, f"{W2}x{H2} -> {OUT_W}x{OUT_H}")
