import type { SxProps, Theme } from '@mui/material';

export const CARD_HOVER_SX: SxProps<Theme> = {
  '&:hover': { bgcolor: 'action.hover' },
};

export const CARD_VARIANT = 'outlined' as const;
