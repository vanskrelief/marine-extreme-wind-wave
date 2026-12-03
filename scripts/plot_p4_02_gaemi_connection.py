"""绘制冻结格点的GAEMI分支吸收证据，不以质心变化表示格点移动。"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.collections import PatchCollection
from matplotlib.patches import Rectangle, Patch

from src.member_b.graph_containment_diagnostic_v1 import load_case, CATALOG
from src.member_b.stage3_handoff_reader import read_json


def plot():
    plt.rcParams.update({'font.family': ['Microsoft YaHei', 'DejaVu Sans'], 'axes.unicode_minus': False})
    case = next(c for c in read_json(ROOT/CATALOG)['cases'] if c['case_id'] == 'GAEMI202403')
    nodes, _, _, _, lat, lon, _, _ = load_case(ROOT, case)
    by_id = {n['node_id']: n for n in nodes}
    fig, axes = plt.subplots(1, 2, figsize=(12, 6.4))
    fig.subplots_adjust(left=.06, right=.98, top=.86, bottom=.24, wspace=.18)
    fig.suptitle('GAEMI：持续小分支进入较大斑块', fontsize=16, y=.97)
    blue, orange = '#4387a7', '#d67c32'
    def cells(ax, node, color, outline=False):
        patches = [Rectangle((lon[k]-.25, lat[k]-.25), .5, .5) for k in node['cells']]
        ax.add_collection(PatchCollection(patches, facecolor='none' if outline else color,
                          edgecolor=color if outline else '#ffffff', linewidth=1.2 if outline else .25, alpha=.95))
    for ax in axes:
        ax.set(xlim=(117.5,132.5), ylim=(19.5,34.5), xlabel='经度（°E）', ylabel='纬度（°N）')
        ax.set_aspect('equal'); ax.grid(alpha=.17); ax.set_axisbelow(True)
    cells(axes[0], by_id[13], blue); cells(axes[0], by_id[14], orange)
    axes[0].set_title('2024-07-23 21Z\n原节点 13 与 14 仍分离', fontsize=12)
    cells(axes[1], by_id[15], blue); cells(axes[1], by_id[14], orange, outline=True)
    axes[1].set_title('2024-07-24 00Z\n节点 15 共 322 格，包含原节点 14 的全部 9 格', fontsize=12)
    a, b = by_id[14], by_id[15]
    axes[1].plot(a['longitude'], a['latitude'], 'o', color=orange, ms=7)
    axes[1].plot(b['longitude'], b['latitude'], 'x', color='#133b58', ms=8, mew=2)
    axes[1].annotate('', xy=(b['longitude'],b['latitude']), xytext=(a['longitude'],a['latitude']),
                     arrowprops={'arrowstyle':'->','linestyle':'--','color':'#304f60','lw':1.5})
    axes[1].text(.03,.97,'斑块质心相差：542 km\n重合格点最近距离：0 km',
                 transform=axes[1].transAxes, va='top', fontsize=9, bbox={'facecolor':'white','alpha':.9,'edgecolor':'none'})
    fig.legend(handles=[Patch(facecolor=blue,label='原大事件斑块（C001）'),
                        Patch(facecolor=orange,label='原小分支（C002）：8 → 8 → 9 格')],
               loc='lower center', bbox_to_anchor=(.5,.13), ncol=2, frameon=False, fontsize=10)
    fig.text(.06,.10,'小分支 10 → 12 → 14 已连续 3 个时次、首末相隔 6 小时；原节点 14 没有后续边。',fontsize=10)
    fig.text(.06,.065,'虚线箭头只表示斑块形状改变后的质心差，不表示原 9 格移动了 542 公里。',fontsize=10)
    fig.text(.06,.025,'仅供连接规则诊断：原事件、掩膜、阈值、编号与人工意见均保留。',fontsize=10,color='#9b4f17')
    target = ROOT/'outputs/p4_02_audit/resolution_r03/gaemi_absorption.png'
    target.parent.mkdir(parents=True,exist_ok=True)
    fig.savefig(target,dpi=180,facecolor='white'); plt.close(fig)
    return target


if __name__ == '__main__':
    print(plot())
