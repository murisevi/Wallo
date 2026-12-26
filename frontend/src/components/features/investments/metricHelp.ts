// frontend/src/components/features/investments/metricHelp.ts
// Plain-language Spanish explanations for each technical investment metric.

export const METRIC_HELP = {
  twr: 'Lo que ha rendido tu cartera, sin contar cuándo metiste o sacaste dinero. Sirve para compararte con un índice.',
  mwr: 'Lo que ha rendido tu dinero de verdad, teniendo en cuenta cuándo lo aportaste.',
  sharpe:
    'Rentabilidad obtenida por cada unidad de riesgo. Por encima de 1 suele considerarse buena.',
  max_drawdown: 'La mayor bajada desde un máximo hasta el mínimo siguiente.',
  twr_annualised:
    'Rentabilidad media anual de la cartera; solo se calcula a partir de un año completo.',
  mwr_annualised:
    'Rentabilidad media anual de tu dinero, teniendo en cuenta cuándo aportaste.',
  volatility: 'Cuánto oscila el valor de tu cartera a lo largo de un año.',
  sortino:
    'Como el ratio de Sharpe, pero solo cuenta como riesgo las caídas por debajo del tipo sin riesgo.',
  calmar: 'Rentabilidad anual dividida entre la mayor caída sufrida en el periodo.',
  var_95:
    'Pérdida diaria que solo se supera en el 5 % peor de las sesiones registradas.',
  positive_months: 'Porcentaje de meses del periodo que cerraron con ganancia.',
  best_day: 'La mayor subida en un solo día del periodo, sin contar aportaciones.',
  worst_day: 'La mayor bajada en un solo día del periodo, sin contar retiradas.',
  beta: 'Cuánto se mueve tu cartera respecto al índice. Un valor de 1 indica un movimiento parecido.',
  alpha:
    'Rentabilidad anual adicional que obtiene tu cartera frente a lo esperado según su beta.',
  correlation:
    'Grado en que tu cartera y el índice se mueven en la misma dirección, entre \u22121 y 1.',
  tracking_error:
    'Cuánto se separa habitualmente la rentabilidad de tu cartera de la del índice.',
  information_ratio:
    'Diferencia de rentabilidad frente al índice por cada unidad de desviación.',
  equivalent_value:
    'Valor que tendrías hoy si hubieras invertido las mismas cantidades en el índice en las mismas fechas.',
  net_contributions:
    'Total aportado a tu cuenta de inversión, descontando retiradas.',
  period_gain:
    'Ganancia o pérdida generada por el mercado en el periodo, sin contar aportaciones ni retiradas.',
  dividends_12m: 'Dividendos brutos cobrados durante los últimos 12 meses.',
  costs_12m:
    'Comisiones, tasas e intereses pagados en los últimos 12 meses sobre el valor medio de la cartera.',
  concentration_top5:
    'Peso conjunto de las 5 posiciones más grandes sobre el valor total.',
  concentration_effective:
    'Número de posiciones de igual tamaño que equivaldrían a tu nivel actual de diversificación.',
  concentration_hhi:
    'Índice de concentración Herfindahl-Hirschman: más cerca de 0 indica mayor reparto y cerca de 1 máxima concentración.',
  yield_on_value:
    'Dividendos brutos de los últimos 12 meses divididos entre el valor actual de las posiciones.',
  yield_on_cost:
    'Dividendos brutos de los últimos 12 meses divididos entre el coste original de compra.',
} as const;
