import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ResultsSearch } from './ResultsSearch';

const t = (key: string, vars?: Record<string, string | number>) => (vars && 'count' in vars ? `${key}:${vars.count}` : key);

function show(activeFilterCount: number) {
  const onClearFilters = vi.fn();
  render(
    <ResultsSearch searchQuery="" onSearchQueryChange={() => {}} debouncedQuery="" presets={[]} activePresetId={null}
      activeFilterCount={activeFilterCount} filteredCount={4} elsewhere={0} onApplyPreset={() => {}} onDeletePreset={() => {}}
      onSavePreset={() => {}} onSaveSearch={() => {}} onClearFilters={onClearFilters}
      toolbar={<button type="button">Filters</button>} t={t} />,
  );
  return onClearFilters;
}

// Beside the search box at every width, so the filters can be cleared without opening them.
describe('ResultsSearch — clearing filters', () => {
  it('offers nothing to clear or save while no filter is set', () => {
    show(0);
    expect(screen.queryByText(/results\.clearNFilter/)).toBeNull();
    expect(screen.queryByText('results.saveSearchButton')).toBeNull();
    expect(screen.getByRole('button', { name: 'Filters' })).toBeInTheDocument();
  });

  it('clears the filters, counting them in words that fit the number', () => {
    const onClearFilters = show(2);
    fireEvent.click(screen.getByRole('button', { name: 'results.clearNFilters:2' }));
    expect(onClearFilters).toHaveBeenCalledOnce();
  });

  it('says "in this tab" when another tab has the matches', () => {
    render(
      <ResultsSearch searchQuery="Ada Sample" onSearchQueryChange={() => {}} debouncedQuery="Ada Sample" presets={[]} activePresetId={null}
        activeFilterCount={0} filteredCount={0} elsewhere={1} onApplyPreset={() => {}} onDeletePreset={() => {}}
        onSavePreset={() => {}} onSaveSearch={() => {}} onClearFilters={() => {}} toolbar={null} t={t} />,
    );
    expect(screen.getByText(/results\.search\.noResultsHere/)).toBeInTheDocument();
  });

  it('uses the singular for one', () => {
    show(1);
    expect(screen.getByRole('button', { name: 'results.clearNFilter:1' })).toBeInTheDocument();
  });
});
