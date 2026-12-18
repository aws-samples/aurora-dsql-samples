# frozen_string_literal: true

ENV["RAILS_ENV"] ||= "test"
require_relative "../config/environment"
require "rails/test_help"

module ActiveSupport
  class TestCase
    # Wrap each test in a transaction that is rolled back when the test ends.
    # Transactions that models open inside a test (for example on save) run
    # as SAVEPOINTs, which Aurora DSQL supports.
    self.use_transactional_tests = true
  end
end
