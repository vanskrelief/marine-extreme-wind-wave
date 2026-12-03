"""单点状态分类函数；直接执行时转入成员B完整版本化流程。"""
import numpy as np

def classify(wind,wave,wind_valid,wave_valid,wind_threshold,wave_threshold):
    """缺测优先；恰好等于阈值计入。未知值不能当成未超阈值。"""
    good_w=np.asarray(wind_valid,dtype=bool)&np.isfinite(wind)
    good_h=np.asarray(wave_valid,dtype=bool)&np.isfinite(wave)
    w=good_w&(wind>=wind_threshold);h=good_h&(wave>=wave_threshold)
    state=np.full(np.shape(wind),'insufficient_data',dtype='<U20')
    good=good_w&good_h
    state[good&~w&~h]='neither'
    state[good&w&~h]='wind_only'
    state[good&~w&h]='wave_only'
    state[good&w&h]='compound'
    return state,good_w,good_h


def main():
    # 所有命令统一进入同一个版本化入口，避免独立脚本混用旧缓存。
    from .run_member_b import cli
    cli()

if __name__ == '__main__':
    main()
