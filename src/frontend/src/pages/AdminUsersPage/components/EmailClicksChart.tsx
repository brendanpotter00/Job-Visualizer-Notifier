import { useMemo } from 'react';
import Box from '@mui/material/Box';
import Typography from '@mui/material/Typography';
import { useTheme } from '@mui/material/styles';
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ResponsiveContainer,
} from 'recharts';
import { format, parseISO } from 'date-fns';
import type { EmailDigestDailyRow } from '../../../features/admin/adminApi';
import { useIsMobile } from '../../../hooks/useIsMobile';
import { RESPONSIVE } from '../../../config/responsive';

interface EmailClicksChartProps {
  /** One row per Chicago day, oldest first. */
  daily: EmailDigestDailyRow[];
  /** Chart height in pixels. Defaults to 280, the signup charts' height. */
  height?: number;
}

interface ChartPoint extends EmailDigestDailyRow {
  label: string;
}

/**
 * Email clicks per day (solid black), with digests sent as a second, dashed
 * gray line. Same container, axes, type and colours as the signup charts above
 * it. `date` is a bare calendar date, so `parseISO` reads it as that local day
 * rather than shifting it through UTC.
 */
export function EmailClicksChart({ daily, height = 280 }: EmailClicksChartProps) {
  const theme = useTheme();
  const isMobile = useIsMobile();
  const h = isMobile ? RESPONSIVE.adminChart.height.compact : height;
  const data = useMemo<ChartPoint[]>(
    () => daily.map((row) => ({ ...row, label: format(parseISO(row.date), 'MMM d') })),
    [daily]
  );

  if (data.length === 0) {
    return (
      <Box sx={{ height: h, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Typography color="text.secondary">No emails yet</Typography>
      </Box>
    );
  }

  return (
    <Box sx={{ width: '100%', height: h }}>
      <ResponsiveContainer>
        <LineChart data={data} margin={{ top: 8, right: 16, bottom: 0, left: -8 }}>
          <CartesianGrid strokeDasharray="3 3" stroke={theme.palette.divider} />
          <XAxis
            dataKey="label"
            tick={{ fill: theme.palette.text.secondary, fontSize: 12 }}
            stroke={theme.palette.divider}
            minTickGap={24}
          />
          <YAxis
            allowDecimals={false}
            tick={{ fill: theme.palette.text.secondary, fontSize: 12 }}
            stroke={theme.palette.divider}
            width={32}
          />
          <Tooltip
            contentStyle={{
              backgroundColor: theme.palette.background.paper,
              border: `1px solid ${theme.palette.divider}`,
              fontSize: 13,
            }}
            labelStyle={{ color: theme.palette.text.primary }}
            labelFormatter={(label: string, payload) => {
              const point = payload?.[0]?.payload as ChartPoint | undefined;
              if (!point) return label;
              return format(parseISO(point.date), 'MMM d, yyyy');
            }}
          />
          <Legend iconType="plainline" wrapperStyle={{ fontSize: 12 }} />
          <Line
            type="linear"
            dataKey="clicks"
            name="Clicks"
            stroke={theme.palette.primary.main}
            strokeWidth={2}
            dot={false}
            isAnimationActive={false}
          />
          <Line
            type="linear"
            dataKey="sends"
            name="Emails sent"
            stroke={theme.palette.text.secondary}
            strokeWidth={2}
            strokeDasharray="4 4"
            dot={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </Box>
  );
}
