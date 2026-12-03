"""Format published continuous errors; never calculate new scientific metrics."""


def table_rows(rows, scope):
    result = []
    for row in rows:
        if row['scope'] != scope:
            continue
        base = {'变量': '风速' if row['field']=='wind_speed' else '有效波高',
                '时效 (h)': row['lead_group'], '单位': row['units']}
        def values(stats, version):
            return {**base, '参考版本': version, 'Bias': stats['bias'], 'MAE': stats['mae'],
                    'RMSE': stats['rmse'], '有效对数': stats['n_pairs'],
                    '预期格点时次数': stats['n_expected_grid_times'],
                    '格点时次覆盖 (%)': 100*stats['coverage_fraction'],
                    '面积覆盖 (%)': 100*stats['area_coverage_fraction'],
                    '面积加权 Bias': stats['area_weighted_bias'],
                    '面积加权 MAE': stats['area_weighted_mae'],
                    '面积加权 RMSE': stats['area_weighted_rmse']}
        result.append(values(row, ' / '.join(row['reference_time_counts']) or '无可用参考'))
        if row['status'] == 'mixed_reference_versions_use_separate_results':
            for version, stats in row['by_reference_version'].items():
                result.append(values(stats, version+'（仅该版本时段）'))
    return result


def report_summary(value):
    result={'status':value['status'],'title':'同期再分析回验（整轮原域）','rows':[],
            'note':'该轮暂无回验结果。','notes':[]}
    if value['status']=='unavailable':
        result['note']='该轮回验资料未通过来源或完整性校验，本报告暂不提供回验指标。'
    elif value['status']=='available':
        result['note']='以下指标适用于所选起报轮次的完整 0–72 h 窗口和原始共同网格；+0 h 单列。'
        result['notes']=['参考为 ERA5 / ERA5T 再分析，不能作为现场观测真值。误差 = 预报 − 参考。',
            '主指标为有效格点时次等权；面积加权指标、逐时效原值及来源见技术依据 JSON。',
            '分母为完整时效组原网格时次数；分版本子行仅使用该版本时段，另有标注。',
            '这些结果属于已查看过程的回验，独立可计分过程为 0；区域事件命中、漏报和空报尚未计分。']
        for row in table_rows(value['rows'],'band'):
            result['rows'].append({'变量':row['变量']+' ('+row['单位']+')',
                '时效 (h)':row['时效 (h)'],'参考版本':row['参考版本'],
                **{name:'—' if row[name] is None else f'{row[name]:.4f}' for name in ('Bias','MAE','RMSE')},
                '有效对 / 预期':f"{row['有效对数']:,} / {row['预期格点时次数']:,}",
                '格点覆盖':f"{row['格点时次覆盖 (%)']:.2f}%",'面积覆盖':f"{row['面积覆盖 (%)']:.2f}%"})
    return result
